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
 * Fixed cylinder assignment (edit MASK1/MASK2/MASK3 in section 3):
 *   - class_id "1" (Cube)     -> Sensor 1 (GPIO 1)  -> Cylinder 1 (GPIO 40)
 *   - class_id "2" (Cylinder) -> Sensor 2 (GPIO 21) -> Cylinder 2 (GPIO 41)
 *   - class_id "0" (Cuboid)   -> Sensor 3 (GPIO 39) -> Cylinder 3 (GPIO 42)
 *
 * Multi-object countdown algorithm (detection merged with Sensor 1):
 *   Each detected object is a node in a FIFO doubly-linked list. The camera
 *   confirms the object right at Sensor 1, so the detection confirmation
 *   itself counts as the Sensor 1 pass: `count` starts at target cylinder - 1
 *   (Cube=0, Cylinder=1, Cuboid=2). A Cube (count 0) has its Cylinder 1 push
 *   scheduled immediately when `new_object` arrives. Sensors 2 and 3 decrement
 *   `count` by 1 when the object breaks their beam; when `count` reaches 0 the
 *   cylinder of that sensor is scheduled to push after the calibrated travel
 *   delay. Sensor 2/3 are counted only on a genuine HIGH -> LOW transition: the
 *   ISR accepts a LOW edge only if the beam had been continuously HIGH
 *   (released) for at least SENSOR_RELEASE_CONFIRM_MS before it, so a long
 *   object that keeps the beam blocked (e.g. a long Cuboid) or contact bounce
 *   cannot produce extra counts. The beam break is latched on the LOW edge and
 *   processed immediately, without waiting for the beam to release
 *   (LOW -> HIGH), because the object may already have cleared the sensor by
 *   the time the event is handled. If a push fires and the object still shows
 *   up at a downstream sensor, that node is treated as a ghost and removed
 *   when the next object's edge is resolved (an object reaching a sensor
 *   while its push is still pending is impossible and dropped as noise).
 *
 * Push guard & glitch filter:
 *   - From the moment an object's count reaches 0 at its station (push
 *     scheduled, position_delay) until the piston has finished pushing
 *     (solenoid HIGH for time_position_high) plus PUSH_GUARD_SETTLE_MS
 *     afterwards, the ISR blanks ONLY that station's own sensor (Cylinder 1
 *     -> Sensor 1, Cylinder 2 -> Sensor 2, Cylinder 3 -> Sensor 3). A pushed
 *     object or piston bouncing on its own beam must not be counted as a pass
 *     of the next queued object. Downstream sensors are NOT blanked: a
 *     trailing object that reaches them during another object's push (e.g.
 *     Cube pushed at Cylinder 1 while a Cuboid is just passing Sensor 3) must
 *     still be counted.
 *   - A pending push (object already passed its sensor, cylinder not fired yet)
 *     can never have a real pass at a downstream sensor inside its travel
 *     delay (transit time between stations is several times longer), so such
 *     an edge is treated as noise and dropped without touching the queue.
 *   - A latched LOW edge is processed only if the beam is still LOW
 *     SENSOR_LOW_CONFIRM_MS later; narrower LOW pulses are electrical noise.
 * Plausibility checks (each edge must match the head queued object):
 *   - Target-station guard: `count` can reach 0 only at the sensor of the
 *     object's own target cylinder. A skip over a missed beam (e.g. a Cuboid
 *     that was not seen by Sensor 2) is credited in one step; an object whose
 *     edge arrives downstream of its own target (e.g. a Cylinder at Sensor 3
 *     without ever being seen by Sensor 2) is reported as MISS for its target
 *     cylinder and discarded, never pushed by the wrong cylinder.
 *   - Minimum transit time: an edge is credited to a node only if enough time
 *     has passed since that node's previous station (creation = Sensor 1).
 *     Thresholds are well below the physical transit times (measured at FAST:
 *     S1->S2 ~2.5-3.1 s, S2->S3 ~4.4 s, S1->S3 ~6.9-7.6 s), so a stray edge
 *     (piston / bounce / unrelated object) arriving right after an object was
 *     created or passed a station is dropped without touching the queue.
 *   - A `new_object` whose id is already in the list is rejected (the same
 *     object must never occupy two queue nodes).
 * ========================================================================= */

static const char *TAG = "SORTING_ESP32";

/* Infrared sensors before each cylinder (Active-LOW) */
#define SENSOR_1_GPIO               GPIO_NUM_1
#define SENSOR_2_GPIO               GPIO_NUM_21
#define SENSOR_3_GPIO               GPIO_NUM_39
#define SENSOR_DEBOUNCE_MS          50
/* A LOW (blocked) edge is counted only if the beam had been continuously HIGH
 * (released) for at least this long before it. Rejects contact bounce and short
 * dropouts while a long object (e.g. a long Cuboid) still blocks the beam. */
#define SENSOR_RELEASE_CONFIRM_MS   30
/* A latched LOW edge is processed only if the beam is still LOW this long
 * after the edge; narrower pulses are electrical glitches and are ignored. */
#define SENSOR_LOW_CONFIRM_MS       20
/* After a push starts, the pushing station's own beam is blanked for the
 * solenoid pulse (time_position_high) plus this settle time (piston retracting
 * / pushed object leaving the beam zone). Other sensors keep counting. */
#define PUSH_GUARD_SETTLE_MS        500

/* Pneumatic Cylinder Solenoid Outputs */
#define POSITION_1_GPIO             GPIO_NUM_40   /* Cylinder 1: MASK1 classes (class_id 1 = Cube)     */
#define POSITION_2_GPIO             GPIO_NUM_41   /* Cylinder 2: MASK2 classes (class_id 2 = Cylinder) */
#define POSITION_3_GPIO             GPIO_NUM_42   /* Cylinder 3: MASK3 classes (class_id 0 = Cuboid)   */

/* Physical Start / Stop Buttons (Active-LOW) */
#define SYSTEM_START_BUTTON_GPIO    GPIO_NUM_6
#define SYSTEM_STOP_BUTTON_GPIO     GPIO_NUM_5

/* Actuator timing (calibrated for conveyor geometry) */
static const TickType_t time_position_high = pdMS_TO_TICKS(500);
static const TickType_t position_delay_1   = pdMS_TO_TICKS(750); /* Detection confirm (Sensor 1) -> Cylinder 1 */
static const TickType_t position_delay     = pdMS_TO_TICKS(1500); /* Sensor 2 -> Cylinder 2 */
static const TickType_t position_delay_3   = pdMS_TO_TICKS(1500); /* Sensor 3 -> Cylinder 3 */

/* Minimum physical transit time between stations (plausibility check for sensor
 * edges). Measured at FAST: S1->S2 ~2.5-3.1 s, S2->S3 ~4.4 s, S1->S3 ~6.9-7.6 s;
 * even at 100% PWM the minimums are ~2.2 s, ~4.0 s and ~6.2 s. Thresholds sit
 * well below those minimums, so a real pass always passes the check. */
static const TickType_t min_transit_s1_to_s2 = pdMS_TO_TICKS(2000);
static const TickType_t min_transit_s2_to_s3 = pdMS_TO_TICKS(2500);
static const TickType_t min_transit_s1_to_s3 = pdMS_TO_TICKS(4500);

/* Conveyor Motor PWM Configuration (20 kHz on GPIO 47)
 * 3 Speed Presets:
 *   - Slow   : 30% PWM
 *   - Medium : 60% PWM (default)
 *   - Fast   : 90% PWM
 */
#define MOTOR_PWM_GPIO                  GPIO_NUM_47
#define MOTOR_PWM_FREQUENCY_HZ          20000
#define MOTOR_PWM_TIMER_RESOLUTION_HZ   40000000
#define MOTOR_PWM_TIMER_PERIOD_TICKS    (MOTOR_PWM_TIMER_RESOLUTION_HZ / MOTOR_PWM_FREQUENCY_HZ)
#define MOTOR_PWM_DUTY_MAX              (MOTOR_PWM_TIMER_PERIOD_TICKS / 2)
#define SPEED_SLOW_PERCENT              30
#define SPEED_MEDIUM_PERCENT            60
#define SPEED_FAST_PERCENT              90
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
#define SENSOR_EVENT_QUEUE_LENGTH       8
#define MAX_TRACKED_OBJECTS             16
#define CLASS_ID_MAX_LENGTH             16

/* Event flags & bits */
#define SYSTEM_STOPPED_BIT              BIT0
#define START_REQUEST_BIT               BIT1
#define SENSOR_GPIO_EVENT_FLAG          (1U << 31)
#define BUTTON_STOP_EVENT               (UINT32_MAX - 1U)
#define ACTUATOR_WAKE_EVENT             (UINT32_MAX - 2U)


/* =========================================================================
 * 2. DATA STRUCTURES & STATE
 * ========================================================================= */

typedef struct object_node {
    bool active;
    int32_t id;                          /* Sequential object id assigned by Pi (0 if unknown) */
    char class_id[CLASS_ID_MAX_LENGTH];  /* "0" Cuboid, "1" Cube, "2" Cylinder */
    uint8_t target_position;             /* Target cylinder number (1..3), resolved from MASK1/MASK2/MASK3 */
    int8_t count;                        /* Remaining sensors before push; starts at target_position - 1 */
    int8_t push_sensor;                  /* Sensor index (0..2) where push was scheduled, -1 = none */
    bool push_fired;                     /* Push already fired; waiting for downstream sensor / completion */
    TickType_t push_scheduled_at;        /* Tick when the push was scheduled */
    int8_t last_sensor;                  /* Last credited station (0 = Sensor 1 at creation, 1 = Sensor 2, 2 = Sensor 3) */
    TickType_t last_event_ticks;         /* Tick of creation / last credited station pass */
    struct object_node *prev;
    struct object_node *next;
} object_node_t;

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

/* Tracked object list (FIFO, oldest first) & per-sensor cursors */
static object_node_t object_pool[MAX_TRACKED_OBJECTS];
static object_node_t *object_head = NULL;
static object_node_t *object_tail = NULL;
static size_t object_count = 0;
static object_node_t *sensor_cursor[3] = {NULL, NULL, NULL};
/* Tick when the beam last became HIGH (released); 0 while the beam is LOW (blocked). */
static volatile TickType_t sensor_high_since_ticks[3] = {0, 0, 0};
/* Tick until which beam-break edges on each sensor are ignored after a push
 * (push guard). 0 = no guard. Written by the actuator task, read by the ISR. */
static volatile TickType_t push_guard_until_ticks[3] = {0, 0, 0};


/* Forward declarations */
static void usb_send_raw_line(const char *line);
static void usb_send_ack_line(const char *line);
static void usb_send_cylinder_feedback(uint32_t cylinder_number, const char *class_id, int32_t object_id);
static void usb_send_cylinder_miss(const char *class_id, int32_t object_id, uint32_t missed_cylinder);
static void usb_send_object_progress(int32_t object_id, const char *class_id, int8_t count, uint32_t sensor_number);
static void usb_send_speed_telemetry(void);
static void system_start_runtime(void);
static void system_stop_runtime(void);


/* =========================================================================
 * 3. FIXED CLASS -> CYLINDER MAPPING (BITMASK PER CYLINDER)
 *
 * Each mask lists the class_ids handled by that cylinder:
 *   bit 0 = class_id "0" (Cuboid), bit 1 = class_id "1" (Cube),
 *   bit 2 = class_id "2" (Cylinder).
 * To move a shape to another cylinder, move its bit between MASK1 / MASK2 /
 * MASK3 and keep the same assignment on the Raspberry Pi side
 * (CLASS_TO_CYLINDER in pi_esp32_comm.py / SHAPE_TO_CYLINDER in the web UI).
 * ========================================================================= */
#define MASK1   (1U << 1)   /* Cylinder 1 <- class_id 1 (Cube)     */
#define MASK2   (1U << 2)   /* Cylinder 2 <- class_id 2 (Cylinder) */
#define MASK3   (1U << 0)   /* Cylinder 3 <- class_id 0 (Cuboid)   */

static int fixed_position_for_class_id(const char *class_id)
{
    if (class_id == NULL || class_id[0] < '0' || class_id[0] > '9' || class_id[1] != '\0') {
        return 0;
    }
    const uint32_t mask = 1U << (uint32_t)(class_id[0] - '0');
    if (mask & MASK1) {
        return 1; /* -> Cylinder 1 */
    }
    if (mask & MASK2) {
        return 2; /* -> Cylinder 2 */
    }
    if (mask & MASK3) {
        return 3; /* -> Cylinder 3 */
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
        "[Core %d] Cylinder %d activated (GPIO%d)",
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

static TickType_t sensor_travel_delay(uint32_t sensor_index)
{
    if (sensor_index == 0) {
        return position_delay_1;
    }
    if (sensor_index == 2) {
        return position_delay_3;
    }
    return position_delay;
}

/* Minimum time an object needs to travel from station `from_sensor`
 * (0 = Sensor 1, 1 = Sensor 2) to station `to_sensor` (1 = Sensor 2, 2 = Sensor 3). */
static TickType_t min_transit_delay(int8_t from_sensor, uint32_t to_sensor)
{
    if (from_sensor <= 0) {
        return (to_sensor >= 2) ? min_transit_s1_to_s3 : min_transit_s1_to_s2;
    }
    return min_transit_s2_to_s3;
}

/* All list helpers below must be called with actuator_queues_mutex held. */
static void object_list_reset(void)
{
    memset(object_pool, 0, sizeof(object_pool));
    for (size_t i = 0; i < MAX_TRACKED_OBJECTS; i++) {
        object_pool[i].push_sensor = -1;
    }
    object_head = NULL;
    object_tail = NULL;
    object_count = 0;
    for (size_t s = 0; s < 3; s++) {
        sensor_cursor[s] = NULL;
        push_guard_until_ticks[s] = 0;
    }
}

static void object_list_remove(object_node_t *node);

static object_node_t *object_list_find(int32_t id)
{
    for (object_node_t *node = object_head; node != NULL; node = node->next) {
        if (node->active && node->id == id) {
            return node;
        }
    }
    return NULL;
}

static object_node_t *object_list_append(int32_t id, const char *class_id, uint8_t target_position)
{
    object_node_t *node = NULL;
    for (size_t i = 0; i < MAX_TRACKED_OBJECTS; i++) {
        if (!object_pool[i].active) {
            node = &object_pool[i];
            break;
        }
    }
    if (node == NULL) {
        /* Pool exhausted: reclaim the oldest node whose push already fired and that
         * is still only kept to consume a downstream sensor event (e.g. many objects
         * pushed at Cylinder 1 with no object ever reaching Sensor 2). */
        for (object_node_t *stale = object_head; stale != NULL; stale = stale->next) {
            if (stale->push_fired) {
                ESP_LOGW(TAG, "Object pool full: reclaiming pushed id=%" PRId32, stale->id);
                object_list_remove(stale);
                break;
            }
        }
        for (size_t i = 0; i < MAX_TRACKED_OBJECTS; i++) {
            if (!object_pool[i].active) {
                node = &object_pool[i];
                break;
            }
        }
    }
    if (node == NULL) {
        return NULL;
    }

    memset(node, 0, sizeof(*node));
    const TickType_t now_ticks = xTaskGetTickCount();
    node->active = true;
    node->id = id;
    strncpy(node->class_id, class_id, sizeof(node->class_id) - 1);
    node->target_position = target_position;
    /* Detection confirmation at Sensor 1 counts as the Sensor 1 pass. */
    node->count = (int8_t)(target_position - 1);
    node->push_sensor = -1;
    node->push_fired = false;
    node->push_scheduled_at = 0;
    node->last_sensor = 0;
    node->last_event_ticks = now_ticks;
    node->prev = object_tail;
    node->next = NULL;

    if (object_tail != NULL) {
        object_tail->next = node;
    } else {
        object_head = node;
    }
    object_tail = node;
    object_count++;

    /* Sensor 1 is merged with camera detection, so only sensors 2 and 3 track
     * the queue. A NULL cursor means the sensor has already seen every queued
     * object. */
    for (size_t s = 1; s < 3; s++) {
        if (sensor_cursor[s] == NULL) {
            sensor_cursor[s] = node;
        }
    }

    if (node->count == 0) {
        /* Cube: target cylinder is 1, so the push is scheduled right now and
         * fires position_delay_1 after detection confirmation. */
        node->push_sensor = 0;
        node->push_scheduled_at = now_ticks;
    }
    return node;
}

static void object_list_remove(object_node_t *node)
{
    if (node == NULL || !node->active) {
        return;
    }

    for (size_t s = 0; s < 3; s++) {
        if (sensor_cursor[s] == node) {
            sensor_cursor[s] = node->next;
        }
    }
    if (node->prev != NULL) {
        node->prev->next = node->next;
    } else {
        object_head = node->next;
    }
    if (node->next != NULL) {
        node->next->prev = node->prev;
    } else {
        object_tail = node->prev;
    }

    node->active = false;
    node->prev = NULL;
    node->next = NULL;
    object_count--;
}

/* Result of processing one sensor beam-break event, reported after mutex release. */
typedef enum {
    SENSOR_RESULT_NONE = 0,
    SENSOR_RESULT_PROGRESS,
    SENSOR_RESULT_MISS,
} sensor_result_kind_t;

typedef struct {
    sensor_result_kind_t kind;
    int32_t id;
    char class_id[CLASS_ID_MAX_LENGTH];
    int8_t count;
    uint32_t sensor_number;
    bool push_scheduled;
} sensor_event_result_t;

static void sensor_gpio_isr_handler(void *arg)
{
    if (!system_running) {
        return;
    }

    const uint32_t sensor_index = (uint32_t)(uintptr_t)arg;
    BaseType_t higher_priority_task_woken = pdFALSE;
    const TickType_t now = xTaskGetTickCountFromISR();
    const int level = gpio_get_level(sensor_gpios[sensor_index]);
    /* Push guard: ignore beam edges while the cylinder of this very station is
     * pushing and settling (own sensor only). */
    const TickType_t guard_until = push_guard_until_ticks[sensor_index];
    const bool guard_active = (int32_t)(guard_until - now) > 0;

    if (level != 0) {
        /* Rising edge: beam released (HIGH). Remember since when it is HIGH so
         * the next LOW edge can be checked to be a genuine HIGH -> LOW transition.
         * If the guard is active, the HIGH time only starts counting once the
         * guard ends. */
        sensor_high_since_ticks[sensor_index] = guard_active ? guard_until : now;
        return;
    }

    /* Falling edge (LOW = object blocks the beam). Count it only once per pass:
     * the beam must have been continuously HIGH for at least
     * SENSOR_RELEASE_CONFIRM_MS before this edge. Contact bounce and brief
     * dropouts while a long object still blocks the beam are ignored, so a long
     * Cuboid cannot produce a second count that would steal the next object's count. */
    const TickType_t high_since = sensor_high_since_ticks[sensor_index];
    sensor_high_since_ticks[sensor_index] = 0; /* beam is blocked until released again */
    if (guard_active) {
        return; /* beam break during a push stroke / settle: not an object pass */
    }
    if (high_since == 0 ||
        (int32_t)(now - high_since) < (int32_t)pdMS_TO_TICKS(SENSOR_RELEASE_CONFIRM_MS)) {
        return;
    }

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

    /* Seed the beam state from the current level before enabling interrupts. */
    const TickType_t now = xTaskGetTickCount();
    for (uint32_t i = 0; i < 3; i++) {
        sensor_high_since_ticks[i] = (gpio_get_level(sensor_gpios[i]) != 0)
            ? (now - pdMS_TO_TICKS(SENSOR_RELEASE_CONFIRM_MS))
            : 0;
    }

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
    TickType_t position_high_start_ticks[3] = {0};
    bool position_output_active[3] = {false};

    sensors_init();

    while (true) {
        TickType_t wait_ticks = portMAX_DELAY;
        const TickType_t now = xTaskGetTickCount();

        /* 1. Turn off cylinder solenoids after push duration (500 ms) */
        for (size_t i = 0; i < 3; i++) {
            if (position_output_active[i]) {
                const TickType_t elapsed = now - position_high_start_ticks[i];
                if (elapsed >= time_position_high) {
                    ESP_ERROR_CHECK(gpio_set_level(position_gpios[i], 0));
                    position_output_active[i] = false;
                    ESP_LOGI(TAG, "Cylinder %zu retracted (GPIO%d LOW)",
                        i + 1, (int)position_gpios[i]);
                } else {
                    const TickType_t rem = time_position_high - elapsed;
                    if (rem < wait_ticks) {
                        wait_ticks = rem;
                    }
                }
            }
        }

        /* 2. Fire scheduled cylinder pushes when the travel delay elapses */
        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        for (object_node_t *node = object_head; node != NULL; ) {
            object_node_t *next = node->next;
            if (node->push_sensor < 0 || node->push_fired) {
                node = next;
                continue;
            }

            const uint32_t push_sensor = (uint32_t)node->push_sensor;
            const TickType_t travel = sensor_travel_delay(push_sensor);
            const TickType_t elapsed = now - node->push_scheduled_at;
            if (elapsed < travel) {
                const TickType_t rem = travel - elapsed;
                if (rem < wait_ticks) {
                    wait_ticks = rem;
                }
                node = next;
                continue;
            }

            if (!system_running) {
                node = next;
                continue;
            }

            const uint32_t cylinder_number = push_sensor + 1;
            const int32_t pushed_id = node->id;
            char pushed_class_id[CLASS_ID_MAX_LENGTH] = {0};
            strncpy(pushed_class_id, node->class_id, sizeof(pushed_class_id) - 1);

            apply_position((int)cylinder_number);
            position_high_start_ticks[push_sensor] = now;
            position_output_active[push_sensor] = true;
            /* Blank ONLY the pushing station's own beam while the piston is
             * extended and settles: the pushed object / piston bouncing on its
             * own sensor must not be taken as a pass of the next queued object.
             * Cylinder 1 -> Sensor 1 (ignored), Cylinder 2 -> Sensor 2,
             * Cylinder 3 -> Sensor 3. Downstream sensors stay active so a
             * trailing object passing them during this push is still counted. */
            push_guard_until_ticks[push_sensor] =
                now + time_position_high + pdMS_TO_TICKS(PUSH_GUARD_SETTLE_MS);
            wait_ticks = 0;

            ESP_LOGI(TAG, "Cylinder %" PRIu32 " pushed object id=%" PRId32 " (%s)",
                cylinder_number, pushed_id, pushed_class_id);
            usb_send_cylinder_feedback(cylinder_number, pushed_class_id, pushed_id);

            if (push_sensor == 2) {
                /* Last sensor: no downstream sensor to resolve this object. */
                object_list_remove(node);
            } else {
                node->push_fired = true;
            }
            node = next;
        }
        xSemaphoreGive(actuator_queues_mutex);

        /* 3. Wait for next sensor trigger or stop event */
        if (xQueueReceive(sensor_event_queue, &sensor_index, wait_ticks) != pdPASS) {
            continue;
        }

        if (sensor_index == ACTUATOR_WAKE_EVENT) {
            continue;
        }

        if (sensor_index == BUTTON_STOP_EVENT) {
            positions_all_off();
            for (size_t i = 0; i < 3; i++) {
                position_output_active[i] = false;
            }
            xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
            object_list_reset();
            xSemaphoreGive(actuator_queues_mutex);
            xEventGroupSetBits(system_event_group, SYSTEM_STOPPED_BIT);
            ESP_LOGI(TAG, "Safe stop: object list cleared and all cylinders off");
            continue;
        }

        if ((sensor_index & SENSOR_GPIO_EVENT_FLAG) != 0) {
            sensor_index &= ~SENSOR_GPIO_EVENT_FLAG;
        }
        /* Sensor 1 is merged with camera detection (new_object counts it), so
         * only the downstream sensors 2 and 3 are processed here. */
        if (sensor_index < 1 || sensor_index >= 3 || !system_running) {
            continue;
        }

        /* The ISR latched the beam break (LOW) the instant it happened. Process
         * it immediately instead of waiting for the beam to release
         * (LOW -> HIGH): the object may already have cleared the sensor. */
        const uint32_t s = sensor_index;

        /* Glitch filter: a real object keeps the beam blocked for much longer
         * than this; a narrow LOW pulse is electrical noise. */
        if (SENSOR_LOW_CONFIRM_MS > 0) {
            vTaskDelay(pdMS_TO_TICKS(SENSOR_LOW_CONFIRM_MS));
            if (!system_running) {
                continue;
            }
            if (gpio_get_level(sensor_gpios[s]) != 0) {
                ESP_LOGW(TAG, "Sensor %" PRIu32 ": ignored short LOW pulse (beam HIGH again)", s + 1);
                continue;
            }
        }
        const TickType_t event_ticks = xTaskGetTickCount();
        sensor_event_result_t result = {0};

        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        if (system_running) {
            object_node_t *node = sensor_cursor[s];
            while (node != NULL) {
                object_node_t *next = node->next;

                if (node->push_sensor >= 0 && (uint32_t)node->push_sensor < s) {
                    const TickType_t travel = sensor_travel_delay((uint32_t)node->push_sensor);
                    if ((event_ticks - node->push_scheduled_at) >= travel) {
                        /* Scheduled push already fired: object is considered sorted.
                         * Resolve this sensor event with the next queued object. */
                        object_list_remove(node);
                        node = next;
                        continue;
                    }

                    /* The push has not fired yet, so this object cannot have
                     * physically reached sensor s + 1 (transit between stations
                     * is several times the travel delay). The edge is noise or
                     * belonged to nothing in the queue: drop it and keep the
                     * node, its cursor and its pending push untouched. */
                    result.kind = SENSOR_RESULT_NONE;
                    break;
                }

                /* This sensor (index s = 1..2) is where the object would be
                 * expected: expected = target_position - count (sensor number
                 * 2..3 minus 1). The target cylinder's sensor is
                 * target_position - 1. */
                const int expected_sensor = (int)node->target_position - (int)node->count;
                const int target_sensor = (int)node->target_position - 1;

                /* Minimum transit time since this node's previous station (or
                 * creation at Sensor 1). An edge arriving faster than a real
                 * object could travel is noise (stray beam break, piston
                 * bounce, unrelated object): drop it, keep the queue. */
                const TickType_t since_last = event_ticks - node->last_event_ticks;
                if (since_last < min_transit_delay(node->last_sensor, s)) {
                    ESP_LOGW(TAG, "Sensor %" PRIu32 ": edge %u ms after id=%" PRId32
                        " last station -> ignored (too fast)",
                        s + 1,
                        (unsigned)((uint64_t)since_last * 1000ULL / configTICK_RATE_HZ),
                        node->id);
                    result.kind = SENSOR_RESULT_NONE;
                    break;
                }

                if (s < expected_sensor) {
                    /* Edge at a station before the object's next expected one
                     * (already passed this station or impossible order): noise. */
                    result.kind = SENSOR_RESULT_NONE;
                    break;
                }

                if (s > target_sensor) {
                    /* Object reached a station downstream of its own target
                     * cylinder without being pushed (e.g. Cylinder seen at
                     * Sensor 3). It can never be sorted any more: report the
                     * missed target cylinder and discard the node. */
                    result.kind = SENSOR_RESULT_MISS;
                    result.id = node->id;
                    result.sensor_number = node->target_position;
                    strncpy(result.class_id, node->class_id, sizeof(result.class_id) - 1);
                    object_list_remove(node);
                    break;
                }

                /* Credit this pass. If the object skipped its expected station
                 * (missed beam, e.g. Cuboid not seen by Sensor 2), catch up so
                 * count reaches 0 only at the target cylinder's own sensor. */
                const int skipped = s - expected_sensor;
                node->count = (int8_t)(node->count - skipped - 1);
                node->last_sensor = (int8_t)s;
                node->last_event_ticks = event_ticks;

                result.kind = SENSOR_RESULT_PROGRESS;
                result.id = node->id;
                result.count = node->count;
                result.sensor_number = s + 1;
                strncpy(result.class_id, node->class_id, sizeof(result.class_id) - 1);

                if (node->count == 0) {
                    /* Reached the cylinder that must push this object
                     * (guaranteed s + 1 == target_position). */
                    node->push_sensor = (int8_t)s;
                    node->push_scheduled_at = event_ticks;
                    result.push_scheduled = true;
                    /* Blank this station's own beam from the pass until the push
                     * has fired and settled: a bounce of the same object (e.g. a
                     * long Cuboid) must not be counted for the next queued object
                     * while this push is still pending. */
                    push_guard_until_ticks[s] =
                        event_ticks + sensor_travel_delay((uint32_t)s) +
                        time_position_high + pdMS_TO_TICKS(PUSH_GUARD_SETTLE_MS);
                }

                /* This sensor has now seen this object; advance its cursor. */
                sensor_cursor[s] = node->next;
                break;
            }
        }
        xSemaphoreGive(actuator_queues_mutex);

        if (result.kind == SENSOR_RESULT_PROGRESS) {
            ESP_LOGI(TAG, "Sensor %" PRIu32 ": object id=%" PRId32 " (%s) count=%d%s",
                s + 1, result.id, result.class_id, (int)result.count,
                result.push_scheduled ? " -> push scheduled" : "");
            usb_send_object_progress(result.id, result.class_id, result.count, s + 1);
        } else if (result.kind == SENSOR_RESULT_MISS) {
            ESP_LOGW(TAG, "Sensor %" PRIu32 ": object id=%" PRId32 " (%s) missed Cylinder %" PRIu32 " -> discarded",
                s + 1, result.id, result.class_id, result.sensor_number);
            usb_send_cylinder_miss(result.class_id, result.id, result.sensor_number);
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
    object_list_reset();
    xSemaphoreGive(actuator_queues_mutex);

    if (sensor_event_queue != NULL) {
        xQueueReset(sensor_event_queue);
    }

    xSemaphoreTake(motor_pwm_mutex, portMAX_DELAY);
    system_running = true;
    motor_pwm_target_percent = configured_speed_percent;
    motor_pwm_ramp_enabled = true;
    xSemaphoreGive(motor_pwm_mutex);

    /* Edges are ignored while the conveyor is stopped, so re-seed the beam state
     * from the current levels: a beam that is HIGH now is ready to count its next
     * HIGH -> LOW transition; a beam that is LOW must be released first. */
    const TickType_t sensor_now = xTaskGetTickCount();
    for (uint32_t i = 0; i < 3; i++) {
        sensor_high_since_ticks[i] = (gpio_get_level(sensor_gpios[i]) != 0)
            ? (sensor_now - pdMS_TO_TICKS(SENSOR_RELEASE_CONFIRM_MS))
            : 0;
    }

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
 *   1) {"event":"new_object","class_id":"0","id":5}  (0=Cuboid->Cyl3, 1=Cube->Cyl1, 2=Cylinder->Cyl2)
 *   2) {"event":"set_speed","speed":75}              (Set conveyor PWM speed 0..100%)
 *   3) {"event":"set_state","running":true}          (Optional remote Start/Stop via USB)
 *   4) {"event":"get_status"}                        (Immediate telemetry sync)
 *   5) {"event":"reset_batch"}                       (Clear tracked objects & all sensor cursors)
 *
 * Feedback sent from ESP32 -> Pi:
 *   - ACK:<received_json>
 *   - xilanh1:y, xilanh2:n, xilanh3:n, class_id:0, id:5
 *   - xilanh1:n, xilanh2:n, xilanh3:n, class_id:0, id:5, miss:y, miss_cylinder:1
 *   - {"event":"object_progress","id":5,"class_id":"0","count":1,"sensor":1}
 *   - {"event":"telemetry","speed":60.0,"target_speed":60,"mode":"automatic","running":true}
 * ========================================================================= */

static int32_t parse_object_id(const cJSON *root)
{
    const cJSON *id_item = cJSON_GetObjectItemCaseSensitive(root, "id");
    if (cJSON_IsNumber(id_item)) {
        return (int32_t)id_item->valueint;
    }
    if (cJSON_IsString(id_item) && id_item->valuestring != NULL) {
        return (int32_t)strtol(id_item->valuestring, NULL, 10);
    }
    return 0;
}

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

    /* Command 1: Queue detected 3D object for countdown-based pushing */
    if (strcmp(event_item->valuestring, "new_object") == 0) {
        char class_str[CLASS_ID_MAX_LENGTH] = {0};
        const cJSON *class_item = cJSON_GetObjectItemCaseSensitive(root, "class_id");
        if (cJSON_IsString(class_item) && class_item->valuestring != NULL) {
            strncpy(class_str, class_item->valuestring, sizeof(class_str) - 1);
        } else if (cJSON_IsNumber(class_item)) {
            snprintf(class_str, sizeof(class_str), "%d", class_item->valueint);
        }
        const int32_t object_id = parse_object_id(root);

        const int target_pos = fixed_position_for_class_id(class_str);
        if (target_pos == 0) {
            ESP_LOGW(TAG, "Unsupported class_id '%s' (expected 0, 1, or 2)", class_str);
            cJSON_Delete(root);
            return;
        }

        if (!system_running) {
            ESP_LOGW(TAG, "Ignored object id=%" PRId32 " %s (%s) because conveyor is stopped",
                object_id, class_str, shape_name_for_class_id(class_str));
            cJSON_Delete(root);
            return;
        }

        bool accepted = false;
        bool push_scheduled_now = false;
        int8_t initial_count = 0;

        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        if (system_running) {
            /* The same object must never occupy two queue nodes: a duplicate id
             * would shift every downstream count and push the wrong cylinder. */
            if (object_id > 0 && object_list_find(object_id) != NULL) {
                ESP_LOGW(TAG, "Ignored duplicate id=%" PRId32 " class_id=%s (already tracked)",
                    object_id, class_str);
            } else {
            object_node_t *node = object_list_append(object_id, class_str, (uint8_t)target_pos);
            if (node != NULL) {
                accepted = true;
                initial_count = node->count;
                push_scheduled_now = (node->push_sensor == 0 && !node->push_fired);
                ESP_LOGI(TAG, "Queued id=%" PRId32 " %s (class_id=%s) count=%d%s [tracked=%zu]",
                    object_id,
                    shape_name_for_class_id(class_str),
                    class_str,
                    (int)node->count,
                    push_scheduled_now ? " -> push scheduled" : "",
                    object_count);
            } else {
                ESP_LOGW(TAG, "Tracked object list full; dropped id=%" PRId32 " class_id=%s",
                    object_id, class_str);
            }
            }
        }
        xSemaphoreGive(actuator_queues_mutex);

        if (accepted) {
            /* Detection confirmation is the Sensor 1 pass: report progress right
             * away so the UI updates without waiting for a Sensor 1 beam break. */
            usb_send_object_progress(object_id, class_str, initial_count, 1);
            if (push_scheduled_now && sensor_event_queue != NULL) {
                /* Wake the actuator task so it fires the Cylinder 1 push after
                 * position_delay_1 even if it is blocked waiting for events. */
                const uint32_t wake_event = ACTUATOR_WAKE_EVENT;
                xQueueSend(sensor_event_queue, &wake_event, 0);
            }
        }

        cJSON_Delete(root);
        return;
    }

    /* Command 2: Adjust conveyor speed (Slow=30%, Medium=60%, Fast=90%) via USB */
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

    /* Command 5: New batch - clear the tracked object list and reset all sensor cursors */
    if (strcmp(event_item->valuestring, "reset_batch") == 0) {
        xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
        object_list_reset();
        xSemaphoreGive(actuator_queues_mutex);
        if (sensor_event_queue != NULL) {
            xQueueReset(sensor_event_queue);
        }
        ESP_LOGI(TAG, "Batch reset: object list cleared, all sensor cursors cleared");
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

static void usb_send_cylinder_feedback(uint32_t cylinder_number, const char *class_id, int32_t object_id)
{
    char line[USB_LINE_BUFFER_SIZE];
    int written = snprintf(
        line,
        sizeof(line),
        "xilanh1:%c, xilanh2:%c, xilanh3:%c, class_id:%s, id:%" PRId32,
        cylinder_number == 1 ? 'y' : 'n',
        cylinder_number == 2 ? 'y' : 'n',
        cylinder_number == 3 ? 'y' : 'n',
        (class_id != NULL && class_id[0] != '\0') ? class_id : "unknown",
        object_id);
    if (written > 0 && (size_t)written < sizeof(line)) {
        ESP_LOGI(TAG, "USB feedback: %s", line);
        usb_send_raw_line(line);
    }
}

static void usb_send_cylinder_miss(const char *class_id, int32_t object_id, uint32_t missed_cylinder)
{
    char line[USB_LINE_BUFFER_SIZE];
    int written = snprintf(
        line,
        sizeof(line),
        "xilanh1:n, xilanh2:n, xilanh3:n, class_id:%s, id:%" PRId32
        ", miss:y, miss_cylinder:%" PRIu32,
        (class_id != NULL && class_id[0] != '\0') ? class_id : "unknown",
        object_id,
        missed_cylinder);
    if (written > 0 && (size_t)written < sizeof(line)) {
        ESP_LOGI(TAG, "USB feedback: %s", line);
        usb_send_raw_line(line);
    }
}

static void usb_send_object_progress(int32_t object_id, const char *class_id, int8_t count, uint32_t sensor_number)
{
    char line[USB_LINE_BUFFER_SIZE];
    int written = snprintf(
        line,
        sizeof(line),
        "{\"event\":\"object_progress\",\"id\":%" PRId32 ",\"class_id\":\"%s\","
        "\"count\":%d,\"sensor\":%" PRIu32 "}",
        object_id,
        (class_id != NULL && class_id[0] != '\0') ? class_id : "unknown",
        (int)count,
        sensor_number);
    if (written > 0 && (size_t)written < sizeof(line)) {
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

    xSemaphoreTake(actuator_queues_mutex, portMAX_DELAY);
    object_list_reset();
    xSemaphoreGive(actuator_queues_mutex);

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
    ESP_LOGI(TAG, "Fixed mapping: Cylinder 1=Cube, Cylinder 2=Cylinder, Cylinder 3=Cuboid (MASK1=0x%X MASK2=0x%X MASK3=0x%X)",
        (unsigned)MASK1, (unsigned)MASK2, (unsigned)MASK3);

    usb_otg_init();
    actuators_init();
    system_buttons_init();
    control_tasks_start();

    control_tasks_ready = true;
    ESP_LOGI(TAG, "System ready! Press START button (GPIO%d) to run conveyor.",
        (int)SYSTEM_START_BUTTON_GPIO);
}
