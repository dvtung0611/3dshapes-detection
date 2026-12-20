#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include <stdlib.h>
#include <stdint.h>
#include <inttypes.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "esp_log.h"
#include "esp_err.h"
#include "esp_timer.h"
#include "driver/gpio.h"
#include "driver/uart.h"
#include "driver/mcpwm_prelude.h"

#include "cJSON.h"
#include "tinyusb.h"
#include "tinyusb_cdc_acm.h"
#include "tinyusb_default_config.h"


/* =========================================================================
 * 1. HARDWARE PINOUT & TIMING CONFIGURATION
 *
 * Fixed cylinder assignment:
 *   - class_id "0" (Cuboid)   -> Sensor 1 (GPIO 1)  -> Xilanh 1 (GPIO 40)
 *   - class_id "1" (Cube)     -> Sensor 3 (GPIO 39) -> Xilanh 3 (GPIO 42)
 *   - class_id "2" (Cylinder) -> Sensor 2 (GPIO 21) -> Xilanh 2 (GPIO 41)
 * ========================================================================= */

static const char *TAG = "SORTING_ESP32";

/* Infrared /光电 Sensors before each cylinder (Active-LOW) */
#define SENSOR_1_GPIO               GPIO_NUM_1
#define SENSOR_2_GPIO               GPIO_NUM_21
#define SENSOR_3_GPIO               GPIO_NUM_39
#define SENSOR_DEBOUNCE_MS          50

/* Pneumatic Cylinder Solenoid Outputs */
#define POSITION_1_GPIO             GPIO_NUM_40   /* Xilanh 1: Cuboid   (class_id 0) */
#define POSITION_2_GPIO             GPIO_NUM_41   /* Xilanh 2: Cylinder (class_id 2) */
#define POSITION_3_GPIO             GPIO_NUM_42   /* Xilanh 3: Cube     (class_id 1) */

/* Physical Start / Stop Buttons (Active-LOW) */
#define SYSTEM_START_BUTTON_GPIO    GPIO_NUM_6
#define SYSTEM_STOP_BUTTON_GPIO     GPIO_NUM_5

/* Actuator timing (calibrated for conveyor geometry) */
static const TickType_t time_position_high = pdMS_TO_TICKS(1000);
/* Delay measured from the moment the sensor beam is broken (after 50 ms debounce)
 * until the cylinder solenoid fires. Kept short (~0.5 s) so the rod extends while
 * the object is still in front of the cylinder instead of passing it. */
static const TickType_t position_delay_1   = pdMS_TO_TICKS(500); /* Sensor 1 -> Xilanh 1 */
static const TickType_t position_delay     = pdMS_TO_TICKS(500); /* Sensor 2/3 -> Xilanh 2/3 */

/* Conveyor Motor PWM Configuration (20 kHz on GPIO 47)
 * 3 Speed Presets:
 *   - Slow   : 50% PWM
 *   - Medium : 65% PWM (default)
 *   - Fast   : 80% PWM
 */
#define MOTOR_PWM_GPIO                  GPIO_NUM_47
#define MOTOR_PWM_FREQUENCY_HZ          20000
#define MOTOR_PWM_TIMER_RESOLUTION_HZ   40000000
#define MOTOR_PWM_TIMER_PERIOD_TICKS    (MOTOR_PWM_TIMER_RESOLUTION_HZ / MOTOR_PWM_FREQUENCY_HZ)
#define MOTOR_PWM_DUTY_MAX              (MOTOR_PWM_TIMER_PERIOD_TICKS / 2)
#define SPEED_SLOW_PERCENT              50
#define SPEED_MEDIUM_PERCENT            65
#define SPEED_FAST_PERCENT              80
#define SPEED_LIMIT_PERCENT             100
#define DEFAULT_RUN_SPEED_PERCENT       SPEED_MEDIUM_PERCENT
#define SPEED_STEP_PERCENT              1
#define STOP_PWM_STEP_PERCENT           5
#define STEP_TIME_MS                    100

/* Bridge UART (CH343 USB-UART on the board's USB port) -> protocol link to Raspberry Pi.
 * Console output is disabled (CONFIG_ESP_CONSOLE_NONE) so JSON lines are never interleaved. */
#define BRIDGE_UART_NUM                 UART_NUM_0
#define BRIDGE_UART_TX_GPIO             GPIO_NUM_43
#define BRIDGE_UART_RX_GPIO             GPIO_NUM_44
#define BRIDGE_UART_BAUDRATE            115200
#define BRIDGE_UART_RX_BUFSIZE          1024

/* Queue & Buffer Sizes */
#define ACTUATOR_TASK_STACK_SIZE        4096
#define USB_RX_BUFFER_SIZE              64
#define USB_LINE_BUFFER_SIZE            256
#define USB_QUEUE_LENGTH                24
#define USB_TX_QUEUE_LENGTH             24
#define USB_TX_LINE_MAX                 (USB_LINE_BUFFER_SIZE + 16)
#define POSITION_QUEUE_LENGTH           16
#define SENSOR_EVENT_QUEUE_LENGTH       8
#define PENDING_ACTIVATION_QUEUE_LENGTH (POSITION_QUEUE_LENGTH + SENSOR_EVENT_QUEUE_LENGTH)
#define CLASS_ID_MAX_LENGTH             16

/* Event flags & bits */
#define SYSTEM_STOPPED_BIT              BIT0
#define START_REQUEST_BIT               BIT1
#define SENSOR_GPIO_EVENT_FLAG          (1U << 31)
#define BUTTON_STOP_EVENT               (UINT32_MAX - 1U)


/* =========================================================================
 * 2. DATA STRUCTURES & STATE
 * ========================================================================= */

typedef struct {
    char class_id[CLASS_ID_MAX_LENGTH];
    uint8_t target_position; /* 1: Cuboid, 2: Cylinder, 3: Cube */
} position_queue_item_t;

typedef struct {
    bool active;
    uint32_t sensor_index;
    size_t position_queue_index;
    TickType_t scheduled_at;
} pending_position_activation_t;

typedef struct {
    uint8_t data[USB_RX_BUFFER_SIZE];
    size_t length;
} usb_message_t;

typedef struct {
    char data[USB_TX_LINE_MAX];
    size_t length;
} usb_tx_item_t;

static const gpio_num_t position_gpios[3] = {
    POSITION_1_GPIO,
    POSITION_2_GPIO,
    POSITION_3_GPIO,
};

static const gpio_num_t sensor_gpios[3] = {
    SENSOR_1_GPIO,
    SENSOR_2_GPIO,
    SENSOR_3_GPIO,
};

/* Synchronization primitives & queues */
static QueueHandle_t usb_rx_queue = NULL;
static QueueHandle_t usb_tx_queue = NULL;
static QueueHandle_t sensor_event_queue = NULL;
static SemaphoreHandle_t actuator_queues_mutex = NULL;
static SemaphoreHandle_t motor_pwm_mutex = NULL;
static SemaphoreHandle_t system_ctrl_mutex = NULL;
static EventGroupHandle_t system_event_group = NULL;
static TaskHandle_t motor_pwm_ramp_task_handle = NULL;

/* USB RX temporary buffer */
static uint8_t usb_rx_buffer[USB_RX_BUFFER_SIZE];
static volatile bool bridge_uart_ready = false;

/* Conveyor & Motor PWM state */
static volatile bool system_running = false;
static volatile bool control_tasks_ready = false;
static volatile bool motor_pwm_ramp_enabled = false;
static uint32_t motor_pwm_current_duty = 0;
static uint32_t motor_pwm_target_percent = 0;
static uint32_t configured_speed_percent = DEFAULT_RUN_SPEED_PERCENT;

static mcpwm_timer_handle_t motor_pwm_timer = NULL;
static mcpwm_cmpr_handle_t motor_pwm_comparator = NULL;
static mcpwm_gen_handle_t motor_pwm_generator = NULL;

/* Object sorting queue & sensor ISR debounce state */
static position_queue_item_t position_queue_items[POSITION_QUEUE_LENGTH];
static size_t position_queue_count = 0;
static pending_position_activation_t pending_activations[PENDING_ACTIVATION_QUEUE_LENGTH];
static volatile bool sensor_seen_event[3] = {false};
static volatile TickType_t sensor_last_event_ticks[3] = {0};


/* Forward declarations */
static void usb_send_raw_line(const char *line);
static void usb_send_ack_line(const char *line);
static void usb_send_cylinder_feedback(uint32_t cylinder_number, const char *class_id);
static void usb_send_speed_telemetry(void);
static void system_start_runtime(void);
static void system_stop_runtime(void);


/* =========================================================================
 * 3. FIXED CLASS -> CYLINDER MAPPING
 * ========================================================================= */

static int fixed_position_for_class_id(const char *class_id)
{
    if (strcmp(class_id, "0") == 0) {
        return 1; /* Cuboid   -> Xilanh 1 */
    }
    if (strcmp(class_id, "1") == 0) {
        return 3; /* Cube     -> Xilanh 3 */
    }
    if (strcmp(class_id, "2") == 0) {
        return 2; /* Cylinder -> Xilanh 2 */
    }
    return 0;
}

static const char *shape_name_for_class_id(const char *class_id)
{
    if (strcmp(class_id, "0") == 0) return "Cuboid";
    if (strcmp(class_id, "1") == 0) return "Cube";
    if (strcmp(class_id, "2") == 0) return "Cylinder";
    return "Unknown";
}


/* =========================================================================
 * 4. ACTUATORS & CONVEYOR MOTOR PWM
 * ========================================================================= */

static void positions_all_off(void)
{
    for (size_t i = 0; i < 3; i++) {
        ESP_ERROR_CHECK(gpio_set_level(position_gpios[i], 0));
    }
}

static void motor_pwm_set_duty(uint32_t duty)
{
    if (duty > MOTOR_PWM_DUTY_MAX) {
        duty = MOTOR_PWM_DUTY_MAX;
    }

    if (duty == 0 || duty == MOTOR_PWM_DUTY_MAX) {
        ESP_ERROR_CHECK(mcpwm_generator_set_force_level(
            motor_pwm_generator, duty == 0 ? 0 : 1, true));
        return;
    }

    const uint32_t compare_ticks = MOTOR_PWM_DUTY_MAX - duty;
    ESP_ERROR_CHECK(mcpwm_comparator_set_compare_value(
        motor_pwm_comparator, compare_ticks));
    ESP_ERROR_CHECK(mcpwm_generator_set_force_level(
        motor_pwm_generator, -1, true));
}

static void actuators_all_off(void)
{
    if (motor_pwm_mutex != NULL) {
        xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
    }
    motor_pwm_ramp_enabled = false;
    motor_pwm_set_duty(0);
    motor_pwm_current_duty = 0;
    if (motor_pwm_mutex != NULL) {
        xSemaphoreGive(motor_pwm_mutex);
    }

    positions_all_off();
}

static void actuators_init(void)
{
    const uint64_t position_pin_mask =
        (1ULL << POSITION_1_GPIO) |
        (1ULL << POSITION_2_GPIO) |
        (1ULL << POSITION_3_GPIO);
    const gpio_config_t position_gpio_config = {
        .pin_bit_mask = position_pin_mask,
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&position_gpio_config));

    const mcpwm_timer_config_t motor_timer_config = {
        .group_id = 0,
        .clk_src = MCPWM_TIMER_CLK_SRC_DEFAULT,
        .resolution_hz = MOTOR_PWM_TIMER_RESOLUTION_HZ,
        .count_mode = MCPWM_TIMER_COUNT_MODE_UP_DOWN,
        .period_ticks = MOTOR_PWM_TIMER_PERIOD_TICKS,
    };
    ESP_ERROR_CHECK(mcpwm_new_timer(&motor_timer_config, &motor_pwm_timer));

    const mcpwm_operator_config_t motor_operator_config = {
        .group_id = 0,
    };
    mcpwm_oper_handle_t motor_operator = NULL;
    ESP_ERROR_CHECK(mcpwm_new_operator(&motor_operator_config, &motor_operator));
    ESP_ERROR_CHECK(mcpwm_operator_connect_timer(motor_operator, motor_pwm_timer));

    const mcpwm_comparator_config_t motor_comparator_config = {
        .flags.update_cmp_on_tez = true,
    };
    ESP_ERROR_CHECK(mcpwm_new_comparator(
        motor_operator, &motor_comparator_config, &motor_pwm_comparator));
    ESP_ERROR_CHECK(mcpwm_comparator_set_compare_value(
        motor_pwm_comparator, MOTOR_PWM_DUTY_MAX / 2));

    const mcpwm_generator_config_t motor_generator_config = {
        .gen_gpio_num = MOTOR_PWM_GPIO,
    };
    ESP_ERROR_CHECK(mcpwm_new_generator(
        motor_operator, &motor_generator_config, &motor_pwm_generator));
    ESP_ERROR_CHECK(mcpwm_generator_set_action_on_timer_event(
        motor_pwm_generator,
        MCPWM_GEN_TIMER_EVENT_ACTION(
            MCPWM_TIMER_DIRECTION_UP,
            MCPWM_TIMER_EVENT_EMPTY,
            MCPWM_GEN_ACTION_LOW)));
    ESP_ERROR_CHECK(mcpwm_generator_set_action_on_compare_event(
        motor_pwm_generator,
        MCPWM_GEN_COMPARE_EVENT_ACTION(
            MCPWM_TIMER_DIRECTION_UP,
            motor_pwm_comparator,
            MCPWM_GEN_ACTION_HIGH)));
    ESP_ERROR_CHECK(mcpwm_generator_set_action_on_compare_event(
        motor_pwm_generator,
        MCPWM_GEN_COMPARE_EVENT_ACTION(
            MCPWM_TIMER_DIRECTION_DOWN,
            motor_pwm_comparator,
            MCPWM_GEN_ACTION_LOW)));
    ESP_ERROR_CHECK(mcpwm_generator_set_force_level(
        motor_pwm_generator, 0, true));

    ESP_ERROR_CHECK(mcpwm_timer_enable(motor_pwm_timer));
    ESP_ERROR_CHECK(mcpwm_timer_start_stop(
        motor_pwm_timer, MCPWM_TIMER_START_NO_STOP));
    actuators_all_off();
}

static void apply_position(int position)
{
    ESP_ERROR_CHECK(gpio_set_level(position_gpios[position - 1], 1));
    ESP_LOGI(
        TAG,
        "[Core %d] Xilanh %d activated (GPIO%d)",
        xPortGetCoreID(),
        position,
        (int)position_gpios[position - 1]);
}

static void motor_pwm_ramp_task(void *arg)
{
    (void)arg;
    uint32_t run_step_duty = (MOTOR_PWM_DUTY_MAX * SPEED_STEP_PERCENT + 99) / 100;
    uint32_t stop_step_duty = (MOTOR_PWM_DUTY_MAX * STOP_PWM_STEP_PERCENT + 99) / 100;
    const TickType_t step_interval = pdMS_TO_TICKS(STEP_TIME_MS);
    if (run_step_duty == 0) {
        run_step_duty = 1;
    }
    if (stop_step_duty == 0) {
        stop_step_duty = 1;
    }

    while (true) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);

        while (true) {
            xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
            if (!motor_pwm_ramp_enabled) {
                xSemaphoreGive(motor_pwm_mutex);
                break;
            }

            const bool is_running = system_running;
            const uint32_t target_pct = is_running ? motor_pwm_target_percent : 0;
            const uint32_t target_duty = (MOTOR_PWM_DUTY_MAX * target_pct) / 100;
            const uint32_t step_duty = is_running ? run_step_duty : stop_step_duty;
            uint32_t duty = motor_pwm_current_duty;

            if (duty < target_duty) {
                duty = (target_duty - duty > step_duty) ? (duty + step_duty) : target_duty;
            } else if (duty > target_duty) {
                duty = (duty - target_duty > step_duty) ? (duty - step_duty) : target_duty;
            } else {
                motor_pwm_ramp_enabled = false;
                xSemaphoreGive(motor_pwm_mutex);
                usb_send_speed_telemetry();
                ESP_LOGI(TAG, "Conveyor PWM reached target=%" PRIu32 "%%", target_pct);
                break;
            }

            motor_pwm_set_duty(duty);
            motor_pwm_current_duty = duty;
            xSemaphoreGive(motor_pwm_mutex);

            ulTaskNotifyTake(pdTRUE, step_interval);
        }
    }
}

/* Periodically reports conveyor speed (%) to Raspberry Pi over USB */
static void conveyor_telemetry_task(void *arg)
{
    (void)arg;
    const TickType_t poll_interval = pdMS_TO_TICKS(250);
    TickType_t last_wake_time = xTaskGetTickCount();
    uint32_t last_sent_duty = UINT32_MAX;
    uint32_t last_sent_target = UINT32_MAX;
    bool last_sent_running = false;
    uint32_t ticks_since_send = 4;

    while (true) {
        vTaskDelayUntil(&last_wake_time, poll_interval);

        xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
        const uint32_t current_duty = motor_pwm_current_duty;
        const uint32_t target_pct =
            system_running ? motor_pwm_target_percent : configured_speed_percent;
        const bool running = system_running;
        xSemaphoreGive(motor_pwm_mutex);

        ticks_since_send++;
        if (current_duty != last_sent_duty ||
            target_pct != last_sent_target ||
            running != last_sent_running ||
            ticks_since_send >= 4) {
            usb_send_speed_telemetry();
            last_sent_duty = current_duty;
            last_sent_target = target_pct;
            last_sent_running = running;
            ticks_since_send = 0;
        }
    }
}


/* =========================================================================
 * 5. SENSORS & CYLINDER CONTROL TASK (CORE 1)
 * ========================================================================= */

static void remove_position_queue_item(
    size_t removed_queue_index,
    uint32_t *sensor_counters[3])
{
    for (size_t i = removed_queue_index; i + 1 < position_queue_count; i++) {
        position_queue_items[i] = position_queue_items[i + 1];
    }
    position_queue_count--;

    for (uint32_t sensor = 0; sensor < 3; sensor++) {
        if (*sensor_counters[sensor] > removed_queue_index) {
            (*sensor_counters[sensor])--;
        }
    }

    for (size_t idx = 0; idx < PENDING_ACTIVATION_QUEUE_LENGTH; idx++) {
        pending_position_activation_t *act = &pending_activations[idx];
        if (!act->active) {
            continue;
        }
        if (act->position_queue_index == removed_queue_index) {
            act->active = false;
        } else if (act->position_queue_index > removed_queue_index) {
            act->position_queue_index--;
        }
    }
}

static void sensor_gpio_isr_handler(void *arg)
{
    if (!system_running) {
        return;
    }

    const uint32_t sensor_index = (uint32_t)(uintptr_t)arg;
    BaseType_t higher_priority_task_woken = pdFALSE;
    const TickType_t now = xTaskGetTickCountFromISR();

    /* Sensors are Active-LOW when an object blocks the beam */
    if (gpio_get_level(sensor_gpios[sensor_index]) != 0) {
        return;
    }

    if (sensor_seen_event[sensor_index] &&
        (now - sensor_last_event_ticks[sensor_index]) < pdMS_TO_TICKS(SENSOR_DEBOUNCE_MS)) {
        return;
    }
    sensor_seen_event[sensor_index] = true;
    sensor_last_event_ticks[sensor_index] = now;

    const uint32_t sensor_event = sensor_index | SENSOR_GPIO_EVENT_FLAG;
    xQueueSendFromISR(sensor_event_queue, &sensor_event, &higher_priority_task_woken);
    if (higher_priority_task_woken == pdTRUE) {
        portYIELD_FROM_ISR();
    }
}

static void sensors_init(void)
{
    const uint64_t sensor_pin_mask =
        (1ULL << SENSOR_1_GPIO) |
        (1ULL << SENSOR_2_GPIO) |
        (1ULL << SENSOR_3_GPIO);
    const gpio_config_t sensor_gpio_config = {
        .pin_bit_mask = sensor_pin_mask,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_ANYEDGE,
    };
    ESP_ERROR_CHECK(gpio_config(&sensor_gpio_config));
    ESP_ERROR_CHECK(gpio_install_isr_service(0));

    for (uint32_t i = 0; i < 3; i++) {
        ESP_ERROR_CHECK(gpio_isr_handler_add(
            sensor_gpios[i],
            sensor_gpio_isr_handler,
            (void *)(uintptr_t)i));
    }
}

static void actuator_control_task(void *arg)
{
    (void)arg;
    uint32_t sensor_index;
    uint32_t cb11 = 0;
    uint32_t cb12 = 0;
    uint32_t cb13 = 0;
    uint32_t *sensor_counters[3] = {&cb11, &cb12, &cb13};
    TickType_t position_high_start_ticks[3] = {0};
    bool position_output_active[3] = {false};

    sensors_init();

    while (true) {
        TickType_t wait_ticks = portMAX_DELAY;
        const TickType_t now = xTaskGetTickCount();

        /* 1. Turn off cylinder solenoid after push duration (1000 ms) */
        for (size_t i = 0; i < 3; i++) {
            if (position_output_active[i]) {
                const TickType_t elapsed = now - position_high_start_ticks[i];
                if (elapsed >= time_position_high) {
                    ESP_ERROR_CHECK(gpio_set_level(position_gpios[i], 0));
                    position_output_active[i] = false;
                    ESP_LOGI(TAG, "Xilanh %zu retracted (GPIO%d LOW)",
                        i + 1, (int)position_gpios[i]);
                } else {
                    const TickType_t rem = time_position_high - elapsed;
                    if (rem < wait_ticks) {
                        wait_ticks = rem;
                    }
                }
            }
        }

        /* 2. Fire scheduled cylinder activations when travel delay elapses */
        for (size_t act_idx = 0; act_idx < PENDING_ACTIVATION_QUEUE_LENGTH; act_idx++) {
            pending_position_activation_t *activation = &pending_activations[act_idx];
            if (!activation->active) {
                continue;
            }

            const TickType_t elapsed = now - activation->scheduled_at;
            const TickType_t active_delay =
                (activation->sensor_index == 0) ? position_delay_1 : position_delay;

            if (elapsed < active_delay) {
                const TickType_t rem = active_delay - elapsed;
                if (rem < wait_ticks) {
                    wait_ticks = rem;
                }
                continue;
            }

            const pending_position_activation_t due = *activation;
            activation->active = false;
            if (!system_running) {
                continue;
            }

            bool position_activated = false;
            char pushed_class_id[CLASS_ID_MAX_LENGTH] = {0};
            const uint32_t act_sensor = due.sensor_index;

            xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
            if (system_running &&
                act_sensor < 3 &&
                due.position_queue_index < position_queue_count &&
                position_queue_items[due.position_queue_index].target_position == act_sensor + 1) {
                strncpy(
                    pushed_class_id,
                    position_queue_items[due.position_queue_index].class_id,
                    sizeof(pushed_class_id) - 1);
                apply_position((int)act_sensor + 1);
                position_high_start_ticks[act_sensor] = now;
                position_output_active[act_sensor] = true;
                wait_ticks = 0;
                remove_position_queue_item(due.position_queue_index, sensor_counters);
                position_activated = true;
            }
            xSemaphoreGive(actuator_queues_mutex);

            if (position_activated) {
                usb_send_cylinder_feedback(act_sensor + 1, pushed_class_id);
            }
        }

        /* 3. Wait for next sensor trigger or stop event */
        if (xQueueReceive(sensor_event_queue, &sensor_index, wait_ticks) != pdPASS) {
            continue;
        }

        if (sensor_index == BUTTON_STOP_EVENT) {
            positions_all_off();
            for (size_t i = 0; i < 3; i++) {
                position_output_active[i] = false;
            }
            xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
            position_queue_count = 0;
            memset(position_queue_items, 0, sizeof(position_queue_items));
            cb11 = 0;
            cb12 = 0;
            cb13 = 0;
            xSemaphoreGive(actuator_queues_mutex);
            memset(pending_activations, 0, sizeof(pending_activations));
            xEventGroupSetBits(system_event_group, SYSTEM_STOPPED_BIT);
            ESP_LOGI(TAG, "Safe stop: queues cleared and all cylinders off");
            continue;
        }

        if ((sensor_index & SENSOR_GPIO_EVENT_FLAG) != 0) {
            sensor_index &= ~SENSOR_GPIO_EVENT_FLAG;
        }
        if (sensor_index >= 3 || !system_running) {
            continue;
        }

        /* Ensure sensor order matches conveyor order (Sensor 1 -> Sensor 2 -> Sensor 3) */
        uint32_t *sensor_counter = sensor_counters[sensor_index];
        bool order_valid = true;
        for (uint32_t prev = 0; prev < sensor_index; prev++) {
            if (*sensor_counter >= *sensor_counters[prev]) {
                order_valid = false;
                break;
            }
        }
        if (!order_valid) {
            continue;
        }

        /* Confirm stable beam break after debounce */
        vTaskDelay(pdMS_TO_TICKS(SENSOR_DEBOUNCE_MS));
        if (!system_running || gpio_get_level(sensor_gpios[sensor_index]) != 0) {
            continue;
        }

        const uint8_t expected_position = (uint8_t)(sensor_index + 1);
        bool matched = false;

        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        if (system_running && *sensor_counter < position_queue_count) {
            if (position_queue_items[*sensor_counter].target_position == expected_position) {
                size_t slot = 0;
                while (slot < PENDING_ACTIVATION_QUEUE_LENGTH && pending_activations[slot].active) {
                    slot++;
                }
                if (slot < PENDING_ACTIVATION_QUEUE_LENGTH) {
                    pending_activations[slot] = (pending_position_activation_t){
                        .active = true,
                        .sensor_index = sensor_index,
                        .position_queue_index = *sensor_counter,
                        .scheduled_at = xTaskGetTickCount(),
                    };
                    (*sensor_counter)++;
                    matched = true;
                } else {
                    ESP_LOGW(TAG, "Pending activation queue full; Xilanh %u dropped", expected_position);
                }
            } else {
                /* Object is meant for a downstream cylinder; advance this sensor's pointer */
                (*sensor_counter)++;
            }
        }
        xSemaphoreGive(actuator_queues_mutex);

        if (matched) {
            ESP_LOGI(TAG, "Sensor %" PRIu32 " matched -> scheduled Xilanh %u",
                sensor_index + 1, expected_position);
        }
    }
}


/* =========================================================================
 * 6. START / STOP RUNTIME & PHYSICAL BUTTONS
 * ========================================================================= */

static void system_start_runtime(void)
{
    xSemaphoreTake(system_ctrl_mutex, portMAX_DELAY);
    if (system_running) {
        xSemaphoreGive(system_ctrl_mutex);
        return;
    }

    xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
    position_queue_count = 0;
    memset(position_queue_items, 0, sizeof(position_queue_items));
    xSemaphoreGive(actuator_queues_mutex);

    if (sensor_event_queue != NULL) {
        xQueueReset(sensor_event_queue);
    }

    xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
    system_running = true;
    motor_pwm_target_percent = configured_speed_percent;
    motor_pwm_ramp_enabled = true;
    xSemaphoreGive(motor_pwm_mutex);

    if (motor_pwm_ramp_task_handle != NULL) {
        xTaskNotifyGive(motor_pwm_ramp_task_handle);
    }

    ESP_LOGI(TAG, "System STARTED (target speed=%" PRIu32 "%%)", configured_speed_percent);
    usb_send_speed_telemetry();
    xSemaphoreGive(system_ctrl_mutex);
}

static void system_stop_runtime(void)
{
    xSemaphoreTake(system_ctrl_mutex, portMAX_DELAY);
    if (!system_running && motor_pwm_current_duty == 0) {
        xSemaphoreGive(system_ctrl_mutex);
        return;
    }

    xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
    system_running = false;
    xSemaphoreGive(actuator_queues_mutex);

    xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
    motor_pwm_target_percent = 0;
    motor_pwm_ramp_enabled = (motor_pwm_current_duty > 0);
    xSemaphoreGive(motor_pwm_mutex);

    if (sensor_event_queue != NULL) {
        xQueueReset(sensor_event_queue);
        xEventGroupClearBits(system_event_group, SYSTEM_STOPPED_BIT);
        const uint32_t stop_event = BUTTON_STOP_EVENT;
        xQueueSendToFront(sensor_event_queue, &stop_event, 0);
        xEventGroupWaitBits(
            system_event_group,
            SYSTEM_STOPPED_BIT,
            pdTRUE,
            pdTRUE,
            pdMS_TO_TICKS(250));
    }
    positions_all_off();

    /* Delegate smooth PWM ramp-down to motor_pwm_ramp_task so USB RX & buttons never block */
    if (motor_pwm_ramp_task_handle != NULL) {
        xTaskNotifyGive(motor_pwm_ramp_task_handle);
    }

    ESP_LOGI(TAG, "System STOPPED (ramping PWM down asynchronously)");
    usb_send_speed_telemetry();
    xSemaphoreGive(system_ctrl_mutex);
}

static bool button_is_pressed(gpio_num_t button_gpio)
{
    if (gpio_get_level(button_gpio) != 0) {
        return false;
    }
    vTaskDelay(pdMS_TO_TICKS(SENSOR_DEBOUNCE_MS));
    return gpio_get_level(button_gpio) == 0;
}

static void system_buttons_task(void *arg)
{
    (void)arg;

    while (!control_tasks_ready) {
        if (button_is_pressed(SYSTEM_START_BUTTON_GPIO)) {
            xEventGroupSetBits(system_event_group, START_REQUEST_BIT);
            while (gpio_get_level(SYSTEM_START_BUTTON_GPIO) == 0) {
                vTaskDelay(pdMS_TO_TICKS(20));
            }
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }

    if ((xEventGroupGetBits(system_event_group) & START_REQUEST_BIT) != 0) {
        xEventGroupClearBits(system_event_group, START_REQUEST_BIT);
        system_start_runtime();
    }

    while (true) {
        if (system_running) {
            if (button_is_pressed(SYSTEM_STOP_BUTTON_GPIO)) {
                ESP_LOGW(TAG, "STOP button pressed");
                system_stop_runtime();
                while (gpio_get_level(SYSTEM_STOP_BUTTON_GPIO) == 0) {
                    vTaskDelay(pdMS_TO_TICKS(20));
                }
            }
        } else {
            if (button_is_pressed(SYSTEM_START_BUTTON_GPIO)) {
                ESP_LOGI(TAG, "START button pressed");
                system_start_runtime();
                while (gpio_get_level(SYSTEM_START_BUTTON_GPIO) == 0) {
                    vTaskDelay(pdMS_TO_TICKS(20));
                }
            }
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

static void system_buttons_init(void)
{
    system_event_group = xEventGroupCreate();
    system_ctrl_mutex = xSemaphoreCreateMutex();
    if (system_event_group == NULL || system_ctrl_mutex == NULL) {
        ESP_LOGE(TAG, "Failed to create system event group / mutex");
        abort();
    }

    const gpio_config_t button_gpio_config = {
        .pin_bit_mask = (1ULL << SYSTEM_START_BUTTON_GPIO) |
                        (1ULL << SYSTEM_STOP_BUTTON_GPIO),
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&button_gpio_config));

    if (xTaskCreatePinnedToCore(
            system_buttons_task, "system_buttons", 3072, NULL, 8, NULL, 0) != pdPASS) {
        ESP_LOGE(TAG, "Failed to create system_buttons task");
        abort();
    }
}


/* =========================================================================
 * 7. USB OTG CDC COMMUNICATION WITH RASPBERRY PI 5
 *
 * Supported JSON commands from Pi -> ESP32:
 *   1) {"event":"new_object","class_id":"0"}  (0=Cuboid->XL1, 1=Cube->XL3, 2=Cylinder->XL2)
 *   2) {"event":"set_speed","speed":75}       (Set conveyor PWM speed 0..100%)
 *   3) {"event":"set_state","running":true}   (Optional remote Start/Stop via USB)
 *
 * Feedback sent from ESP32 -> Pi:
 *   - ACK:<received_json>
 *   - xilanh1:y, xilanh2:n, xilanh3:n, class_id:0
 *   - {"event":"telemetry","speed":100.0,"target_speed":100,"mode":"automatic","running":true}
 * ========================================================================= */

static void process_usb_command(const char *payload)
{
    cJSON *root = cJSON_Parse(payload);
    if (root == NULL) {
        ESP_LOGW(TAG, "Invalid JSON over USB: %s", payload);
        return;
    }

    const cJSON *event_item = cJSON_GetObjectItemCaseSensitive(root, "event");
    if (!cJSON_IsString(event_item) || event_item->valuestring == NULL) {
        cJSON_Delete(root);
        return;
    }

    /* Command 1: Queue detected 3D object to its fixed cylinder */
    if (strcmp(event_item->valuestring, "new_object") == 0) {
        char class_str[CLASS_ID_MAX_LENGTH] = {0};
        const cJSON *class_item = cJSON_GetObjectItemCaseSensitive(root, "class_id");
        if (cJSON_IsString(class_item) && class_item->valuestring != NULL) {
            strncpy(class_str, class_item->valuestring, sizeof(class_str) - 1);
        } else if (cJSON_IsNumber(class_item)) {
            snprintf(class_str, sizeof(class_str), "%d", class_item->valueint);
        }

        const int target_pos = fixed_position_for_class_id(class_str);
        if (target_pos == 0) {
            ESP_LOGW(TAG, "Unsupported class_id '%s' (expected 0, 1, or 2)", class_str);
            cJSON_Delete(root);
            return;
        }

        if (!system_running) {
            ESP_LOGW(TAG, "Ignored object %s (%s) because conveyor is stopped",
                class_str, shape_name_for_class_id(class_str));
            cJSON_Delete(root);
            return;
        }

        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        if (system_running && position_queue_count < POSITION_QUEUE_LENGTH) {
            position_queue_item_t *item = &position_queue_items[position_queue_count++];
            strcpy(item->class_id, class_str);
            item->target_position = (uint8_t)target_pos;
            ESP_LOGI(TAG, "Queued %s (class_id=%s) -> Xilanh %d [queue=%zu]",
                shape_name_for_class_id(class_str),
                class_str,
                target_pos,
                position_queue_count);
        } else if (position_queue_count >= POSITION_QUEUE_LENGTH) {
            ESP_LOGW(TAG, "Position queue full; dropped class_id=%s", class_str);
        }
        xSemaphoreGive(actuator_queues_mutex);

        cJSON_Delete(root);
        return;
    }

    /* Command 2: Adjust conveyor speed (Slow=50%, Medium=65%, Fast=80%) via USB */
    if (strcmp(event_item->valuestring, "set_speed") == 0) {
        const cJSON *level_item = cJSON_GetObjectItemCaseSensitive(root, "level");
        const cJSON *speed_item = cJSON_GetObjectItemCaseSensitive(root, "speed");
        long requested = -1;

        if (cJSON_IsString(level_item) && level_item->valuestring != NULL) {
            if (strcmp(level_item->valuestring, "slow") == 0) {
                requested = SPEED_SLOW_PERCENT;
            } else if (strcmp(level_item->valuestring, "medium") == 0) {
                requested = SPEED_MEDIUM_PERCENT;
            } else if (strcmp(level_item->valuestring, "fast") == 0) {
                requested = SPEED_FAST_PERCENT;
            }
        }
        if (requested < 0) {
            if (cJSON_IsNumber(speed_item)) {
                requested = (long)(speed_item->valuedouble + 0.5);
            } else if (cJSON_IsString(speed_item) && speed_item->valuestring != NULL) {
                requested = strtol(speed_item->valuestring, NULL, 10);
            }
        }

        if (requested < 0 || requested > SPEED_LIMIT_PERCENT) {
            ESP_LOGW(TAG, "Invalid speed value (expected 0..%d)", SPEED_LIMIT_PERCENT);
            cJSON_Delete(root);
            return;
        }

        bool notify_ramp = false;
        xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
        configured_speed_percent = (uint32_t)requested;
        if (system_running) {
            motor_pwm_target_percent = configured_speed_percent;
            motor_pwm_ramp_enabled = true;
            notify_ramp = true;
        }
        xSemaphoreGive(motor_pwm_mutex);

        if (notify_ramp && motor_pwm_ramp_task_handle != NULL) {
            xTaskNotifyGive(motor_pwm_ramp_task_handle);
        }

        ESP_LOGI(TAG, "Conveyor target speed set via USB to %" PRIu32 "%%",
            configured_speed_percent);
        usb_send_speed_telemetry();
        cJSON_Delete(root);
        return;
    }

    /* Command 3: Start / Stop conveyor via USB */
    if (strcmp(event_item->valuestring, "set_state") == 0) {
        const cJSON *run_item = cJSON_GetObjectItemCaseSensitive(root, "running");
        if (cJSON_IsBool(run_item)) {
            if (cJSON_IsTrue(run_item)) {
                system_start_runtime();
            } else {
                system_stop_runtime();
            }
        }
        cJSON_Delete(root);
        return;
    }

    /* Command 4: Immediate telemetry sync when Pi connects / hot-plugs over USB */
    if (strcmp(event_item->valuestring, "get_status") == 0) {
        usb_send_speed_telemetry();
        cJSON_Delete(root);
        return;
    }

    cJSON_Delete(root);
}

static void usb_cdc_rx_callback(int itf, cdcacm_event_t *event)
{
    (void)event;
    /* Drain entire TinyUSB RX FIFO so commands >64 bytes or back-to-back commands never stall */
    while (true) {
        size_t rx_size = 0;
        esp_err_t ret = tinyusb_cdcacm_read(
            itf, usb_rx_buffer, sizeof(usb_rx_buffer), &rx_size);
        if (ret != ESP_OK || rx_size == 0) {
            break;
        }

        usb_message_t message = {
            .length = rx_size,
        };
        memcpy(message.data, usb_rx_buffer, rx_size);
        if (xQueueSend(usb_rx_queue, &message, 0) != pdTRUE) {
            ESP_LOGW(TAG, "USB RX queue full; dropping data");
            break;
        }
    }
}

static void bridge_uart_rx_task(void *arg)
{
    (void)arg;
    uint8_t chunk[USB_RX_BUFFER_SIZE];
    while (true) {
        int rx_size = uart_read_bytes(
            BRIDGE_UART_NUM, chunk, sizeof(chunk), pdMS_TO_TICKS(20));
        if (rx_size <= 0) {
            continue;
        }
        usb_message_t message = {
            .length = (size_t)rx_size,
        };
        memcpy(message.data, chunk, (size_t)rx_size);
        if (xQueueSend(usb_rx_queue, &message, pdMS_TO_TICKS(20)) != pdTRUE) {
            ESP_LOGW(TAG, "Bridge UART RX queue full; dropping data");
        }
    }
}

static void bridge_uart_init(void)
{
    const uart_config_t uart_config = {
        .baud_rate = BRIDGE_UART_BAUDRATE,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    esp_err_t err = uart_driver_install(
        BRIDGE_UART_NUM, BRIDGE_UART_RX_BUFSIZE, 0, 0, NULL, 0);
    if (err == ESP_OK) {
        err = uart_param_config(BRIDGE_UART_NUM, &uart_config);
    }
    if (err == ESP_OK) {
        err = uart_set_pin(
            BRIDGE_UART_NUM,
            BRIDGE_UART_TX_GPIO,
            BRIDGE_UART_RX_GPIO,
            UART_PIN_NO_CHANGE,
            UART_PIN_NO_CHANGE);
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Could not init bridge UART: %s", esp_err_to_name(err));
        return;
    }

    bridge_uart_ready = true;
    if (xTaskCreatePinnedToCore(
            bridge_uart_rx_task, "bridge_uart_rx", 3072, NULL, 6, NULL, 0) != pdPASS) {
        ESP_LOGE(TAG, "Could not create bridge UART RX task");
        abort();
    }
    ESP_LOGI(TAG, "Bridge UART ready on TX=GPIO%d RX=GPIO%d at %d baud",
        (int)BRIDGE_UART_TX_GPIO, (int)BRIDGE_UART_RX_GPIO, BRIDGE_UART_BAUDRATE);
}

static void usb_send_bytes(const char *data, size_t length)
{
    if (bridge_uart_ready) {
        uart_write_bytes(BRIDGE_UART_NUM, data, length);
    }
    if (!tud_mounted()) {
        return;
    }
    size_t queued = tinyusb_cdcacm_write_queue(
        TINYUSB_CDC_ACM_0, (const uint8_t *)data, length);
    if (queued != length) {
        return;
    }
    tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(100));
}

static void usb_enqueue_tx(const char *data, size_t length)
{
    if (usb_tx_queue == NULL || length == 0 || length >= USB_TX_LINE_MAX) {
        return;
    }
    usb_tx_item_t item = {
        .length = length,
    };
    memcpy(item.data, data, length);
    item.data[length] = '\0';
    xQueueSend(usb_tx_queue, &item, 0);
}

static void usb_tx_task(void *arg)
{
    (void)arg;
    usb_tx_item_t item;
    while (true) {
        if (xQueueReceive(usb_tx_queue, &item, portMAX_DELAY) == pdTRUE) {
            usb_send_bytes(item.data, item.length);
        }
    }
}

static void usb_send_raw_line(const char *line)
{
    char response[USB_LINE_BUFFER_SIZE + 2];
    int len = snprintf(response, sizeof(response), "%s\n", line);
    if (len > 0 && (size_t)len < sizeof(response)) {
        usb_enqueue_tx(response, (size_t)len);
    }
}

static void usb_send_ack_line(const char *line)
{
    char response[USB_LINE_BUFFER_SIZE + 8];
    int len = snprintf(response, sizeof(response), "ACK:%s\n", line);
    if (len > 0 && (size_t)len < sizeof(response)) {
        usb_enqueue_tx(response, (size_t)len);
    }
}

static void usb_send_cylinder_feedback(uint32_t cylinder_number, const char *class_id)
{
    char line[USB_LINE_BUFFER_SIZE];
    int written = snprintf(
        line,
        sizeof(line),
        "xilanh1:%c, xilanh2:%c, xilanh3:%c, class_id:%s",
        cylinder_number == 1 ? 'y' : 'n',
        cylinder_number == 2 ? 'y' : 'n',
        cylinder_number == 3 ? 'y' : 'n',
        (class_id != NULL && class_id[0] != '\0') ? class_id : "unknown");
    if (written > 0 && (size_t)written < sizeof(line)) {
        ESP_LOGI(TAG, "USB feedback: %s", line);
        usb_send_raw_line(line);
    }
}

static void usb_send_speed_telemetry(void)
{
    if (motor_pwm_mutex == NULL) {
        return;
    }

    xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
    const uint32_t current_duty = motor_pwm_current_duty;
    const uint32_t target_pct = system_running
        ? motor_pwm_target_percent
        : configured_speed_percent;
    const bool running = system_running;
    xSemaphoreGive(motor_pwm_mutex);

    const float speed_pct =
        ((float)current_duty * 100.0f) / (float)MOTOR_PWM_DUTY_MAX;
    const char *mode_name = running ? "automatic" : "stopped";

    char line[USB_LINE_BUFFER_SIZE];
    int written = snprintf(
        line,
        sizeof(line),
        "{\"event\":\"telemetry\",\"speed\":%.1f,\"target_speed\":%" PRIu32
        ",\"mode\":\"%s\",\"running\":%s}",
        speed_pct,
        target_pct,
        mode_name,
        running ? "true" : "false");
    if (written > 0 && (size_t)written < sizeof(line)) {
        usb_send_raw_line(line);
    }
}

static void usb_cdc_task(void *arg)
{
    (void)arg;
    usb_message_t message;
    char line_buffer[USB_LINE_BUFFER_SIZE];
    size_t line_length = 0;
    bool dropping_long_line = false;

    while (true) {
        if (xQueueReceive(usb_rx_queue, &message, portMAX_DELAY) != pdTRUE) {
            continue;
        }

        for (size_t i = 0; i < message.length; i++) {
            char ch = (char)message.data[i];
            if (ch == '\r' || ch == '\n') {
                if (!dropping_long_line && line_length > 0) {
                    line_buffer[line_length] = '\0';
                    ESP_LOGI(TAG, "USB RX: %s", line_buffer);
                    process_usb_command(line_buffer);
                    usb_send_ack_line(line_buffer);
                }
                line_length = 0;
                dropping_long_line = false;
                continue;
            }
            if (dropping_long_line) {
                continue;
            }
            if (line_length < sizeof(line_buffer) - 1) {
                line_buffer[line_length++] = ch;
            } else {
                line_length = 0;
                dropping_long_line = true;
            }
        }
    }
}

static void usb_otg_init(void)
{
    usb_rx_queue = xQueueCreate(USB_QUEUE_LENGTH, sizeof(usb_message_t));
    usb_tx_queue = xQueueCreate(USB_TX_QUEUE_LENGTH, sizeof(usb_tx_item_t));
    if (usb_rx_queue == NULL || usb_tx_queue == NULL) {
        ESP_LOGE(TAG, "Could not create USB OTG queues");
        abort();
    }

    bridge_uart_init();

    const tinyusb_config_t tusb_config = TINYUSB_DEFAULT_CONFIG();
    ESP_ERROR_CHECK(tinyusb_driver_install(&tusb_config));

    const tinyusb_config_cdcacm_t cdc_config = {
        .cdc_port = TINYUSB_CDC_ACM_0,
        .callback_rx = usb_cdc_rx_callback,
        .callback_rx_wanted_char = NULL,
        .callback_line_state_changed = NULL,
        .callback_line_coding_changed = NULL,
    };
    ESP_ERROR_CHECK(tinyusb_cdcacm_init(&cdc_config));

    if (xTaskCreatePinnedToCore(
            usb_tx_task, "usb_tx", 3072, NULL, 5, NULL, 0) != pdPASS) {
        ESP_LOGE(TAG, "Could not create USB TX task");
        abort();
    }
    if (xTaskCreatePinnedToCore(
            usb_cdc_task, "usb_cdc", 4096, NULL, 6, NULL, 0) != pdPASS) {
        ESP_LOGE(TAG, "Could not create USB RX task");
        abort();
    }
    ESP_LOGI(TAG, "USB OTG CDC ready");
}


/* =========================================================================
 * 8. CONTROL TASKS INIT & APP_MAIN
 * ========================================================================= */

static void control_tasks_start(void)
{
    sensor_event_queue = xQueueCreate(SENSOR_EVENT_QUEUE_LENGTH, sizeof(uint32_t));
    actuator_queues_mutex = xSemaphoreCreateMutex();
    motor_pwm_mutex = xSemaphoreCreateMutex();
    if (sensor_event_queue == NULL ||
        actuator_queues_mutex == NULL ||
        motor_pwm_mutex == NULL) {
        ESP_LOGE(TAG, "Could not create control queues/mutexes");
        abort();
    }

    if (xTaskCreatePinnedToCore(
            motor_pwm_ramp_task,
            "motor_pwm_ramp",
            ACTUATOR_TASK_STACK_SIZE,
            NULL,
            5,
            &motor_pwm_ramp_task_handle,
            1) != pdPASS) {
        ESP_LOGE(TAG, "Could not create motor PWM ramp task");
        abort();
    }

    if (xTaskCreatePinnedToCore(
            conveyor_telemetry_task,
            "conveyor_telemetry",
            3072,
            NULL,
            4,
            NULL,
            0) != pdPASS) {
        ESP_LOGE(TAG, "Could not create telemetry task");
        abort();
    }

    if (xTaskCreatePinnedToCore(
            actuator_control_task,
            "actuator_control",
            ACTUATOR_TASK_STACK_SIZE,
            NULL,
            7,
            NULL,
            1) != pdPASS) {
        ESP_LOGE(TAG, "Could not create actuator control task");
        abort();
    }
}

void app_main(void)
{
    ESP_LOGI(TAG, "Starting 3D Shapes Sorting Controller (USB OTG Mode)");
    ESP_LOGI(TAG, "Fixed mapping: Xilanh 1=Cuboid, Xilanh 2=Cylinder, Xilanh 3=Cube");

    usb_otg_init();
    actuators_init();
    system_buttons_init();
    control_tasks_start();

    control_tasks_ready = true;
    ESP_LOGI(TAG, "System ready! Press START button (GPIO%d) to run conveyor.",
        (int)SYSTEM_START_BUTTON_GPIO);
}
