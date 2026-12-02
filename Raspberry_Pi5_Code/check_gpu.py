import ncnn

print("NCNN version:", ncnn.__version__)
print("GPU count:", ncnn.get_gpu_count())

for i in range(ncnn.get_gpu_count()):
    info = ncnn.get_gpu_info(i)
    print(info.device_name())