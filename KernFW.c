/*
 * Copyright : (C) 2022 Phytium Information Technology, Inc.
 * All Rights Reserved.
 *
 * FilePath: slaver_00_example.c
 * Description: Official echo demo + FFT + DOA hotmap processing
 */

#include <stdio.h>
#include <openamp/open_amp.h>
#include <metal/alloc.h>
#include "platform_info.h"
#include "rpmsg_service.h"
#include <metal/sleep.h>
#include "rsc_table.h"
#include "fcache.h"
#include "fdebug.h"
#include "fpsci.h"
#include "platform_info.h"
#include "helper.h"
#include "rpmsg_service.h"
#include "openamp_configs.h"
#include "rsc_table.h"
#include "libmetal_configs.h"
#include "slaver_00_example.h"

#define SLAVE_DEBUG_TAG "    SLAVE_00"
#define SLAVE_DEBUG_I(format, ...) FT_DEBUG_PRINT_I( SLAVE_DEBUG_TAG, format, ##__VA_ARGS__)
#define SLAVE_DEBUG_E(format, ...) FT_DEBUG_PRINT_E( SLAVE_DEBUG_TAG, format, ##__VA_ARGS__)

#define MAX_DATA_LENGTH       (RPMSG_BUFFER_SIZE / 2)
#define DEVICE_CORE_START     0x0001U
#define DEVICE_CORE_SHUTDOWN  0x0002U
#define DEVICE_CORE_CHECK     0x0003U
#define CMD_AUDIO_PROCESS     0x0004U
#define CMD_DOA_PROCESS       0x0005U

 /* FFT 参数 */
#define FFT_SIZE 256

static volatile int shutdown_req = 0;
struct remoteproc remoteproc_slave_00;
static struct rpmsg_device* rpdev_slave_00 = NULL;

typedef struct {
    uint32_t command;
    uint16_t length;
    char data[MAX_DATA_LENGTH];
} ProtocolData;

static ProtocolData protocol_data;

static struct remote_resource_table __resource resources __attribute__((used)) = {
    1, NUM_TABLE_ENTRIES, {0, 0,},
    { offsetof(struct remote_resource_table, rpmsg_vdev), },
    { RSC_VDEV, VIRTIO_ID_RPMSG_, VDEV_NOTIFYID, RPMSG_IPU_C0_FEATURES, 0, 0, 0, NUM_VRINGS, {0, 0}, },
    {SLAVE00_TX_VRING_ADDR, VRING_ALIGN, SLAVE00_VRING_NUM, 1, 0},
    {SLAVE00_RX_VRING_ADDR, VRING_ALIGN, SLAVE00_VRING_NUM, 2, 0},
};

static metal_phys_addr_t poll_phys_addr = SLAVE00_KICK_IO_ADDR;
struct metal_device kick_driver_00 = {
    .name = SLAVE_00_KICK_DEV_NAME, .bus = NULL, .num_regions = 1,
    .regions = { {.virt = (void*)SLAVE00_KICK_IO_ADDR, .physmap = &poll_phys_addr, .size = 0x1000, .page_shift = -1UL, .page_mask = -1UL, .mem_flags = SLAVE00_SOURCE_TABLE_ATTRIBUTE, .ops = {NULL}, } },
    .irq_num = 1, .irq_info = (void*)SLAVE_00_SGI,
};

struct remoteproc_priv slave_00_priv = {
    .kick_dev_name = SLAVE_00_KICK_DEV_NAME, .kick_dev_bus_name = KICK_BUS_NAME, .cpu_id = MASTER_CORE_MASK,
    .src_table_attribute = SLAVE00_SOURCE_TABLE_ATTRIBUTE,
    .share_mem_va = SLAVE00_SHARE_MEM_ADDR, .share_mem_pa = SLAVE00_SHARE_MEM_ADDR,
    .share_buffer_offset = SLAVE00_VRING_SIZE, .share_mem_size = SLAVE00_SHARE_MEM_SIZE, .share_mem_attribute = SLAVE00_SHARE_BUFFER_ATTRIBUTE
};

/* FFT 旋转因子表 */
static const int16_t twiddle_real[FFT_SIZE / 2] = {
    32767, 32757, 32728, 32678, 32609, 32520, 32412, 32284,
    32137, 31970, 31785, 31580, 31356, 31113, 30851, 30571,
    30272, 29955, 29620, 29267, 28897, 28509, 28104, 27682,
    27244, 26789, 26318, 25831, 25328, 24810, 24276, 23727,
    23164, 22586, 21994, 21387, 20767, 20134, 19487, 18827,
    18155, 17471, 16775, 16067, 15348, 14619, 13879, 13129,
    12369, 11600, 10823, 10037, 9243, 8442, 7634, 6820,
    6000, 5175, 4346, 3513, 2676, 1836, 994, 150
};
static const int16_t twiddle_imag[FFT_SIZE / 2] = {
    0, -803, -1605, -2406, -3205, -4002, -4796, -5587,
    -6374, -7156, -7934, -8706, -9472, -10232, -10985, -11731,
    -12469, -13200, -13923, -14637, -15342, -16038, -16724, -17402,
    -18069, -18725, -19373, -20010, -20637, -21254, -21860, -22455,
    -23038, -23610, -24170, -24719, -25255, -25779, -26291, -26791,
    -27277, -27751, -28212, -28660, -29094, -29515, -29923, -30317,
    -30697, -31063, -31415, -31753, -32076, -32385, -32680, -32960,
    -33225, -33475, -33711, -33932, -34138, -34329, -34505, -34666
};

static void bit_reverse(int16_t* data, int n)
{
    int i, j, k;
    int16_t tmp;
    for (i = 1, j = 0; i < n; i++) {
        k = n >> 1;
        while (j >= k) { j -= k; k >>= 1; }
        j += k;
        if (j > i) {
            tmp = data[i * 2]; data[i * 2] = data[j * 2]; data[j * 2] = tmp;
            tmp = data[i * 2 + 1]; data[i * 2 + 1] = data[j * 2 + 1]; data[j * 2 + 1] = tmp;
        }
    }
}

static void fft_q15(int16_t* data, int n)
{
    int step, group, pair;
    int32_t w_real, w_imag, t_real, t_imag, u_real, u_imag;
    int twiddle_idx;
    bit_reverse(data, n);
    for (step = 2; step <= n; step <<= 1) {
        int half = step >> 1;
        for (group = 0; group < n; group += step) {
            for (pair = 0; pair < half; pair++) {
                int idx1 = (group + pair) * 2;
                int idx2 = (group + pair + half) * 2;
                twiddle_idx = pair * (FFT_SIZE / step);
                w_real = twiddle_real[twiddle_idx];
                w_imag = twiddle_imag[twiddle_idx];
                u_real = (data[idx2] * w_real - data[idx2 + 1] * w_imag) >> 15;
                u_imag = (data[idx2] * w_imag + data[idx2 + 1] * w_real) >> 15;
                t_real = data[idx1] + u_real;
                t_imag = data[idx1 + 1] + u_imag;
                u_real = data[idx1] - u_real;
                u_imag = data[idx1 + 1] - u_imag;
                data[idx2] = u_real;
                data[idx2 + 1] = u_imag;
                data[idx1] = t_real;
                data[idx1 + 1] = t_imag;
            }
        }
    }
}

static void calc_magnitude(int16_t* data, int n, int16_t* mag)
{
    for (int i = 0; i < n / 2; i++) {
        int32_t real = data[i * 2], imag = data[i * 2 + 1];
        mag[i] = (int16_t)((real * real + imag * imag) >> 16);
    }
}

int parse_protocol_data(const char* input, size_t input_size, ProtocolData* output)
{
    if (input_size < 6) return -1;
    output->command = *((uint32_t*)input);
    input += 4;
    output->length = *((uint16_t*)input);
    input += 2;
    if (output->length > MAX_DATA_LENGTH) return -2;
    memcpy(output->data, input, output->length);
    return 0;
}

static int rpmsg_endpoint_cb(struct rpmsg_endpoint* ept, void* data, size_t len, uint32_t src, void* priv)
{
    (void)priv; (void)src;
    int ret;
    SLAVE_DEBUG_I("src:0x%x", src);
    ept->dest_addr = src;

    ret = parse_protocol_data((char*)data, len, &protocol_data);
    if (ret != 0) {
        SLAVE_DEBUG_E("parse protocol data error,ret:%d", ret);
        return RPMSG_SUCCESS;
    }
    SLAVE_DEBUG_I("command:0x%x,length:%d.", protocol_data.command, protocol_data.length);

    switch (protocol_data.command) {
    case DEVICE_CORE_START:
        break;
    case DEVICE_CORE_SHUTDOWN:
        shutdown_req = 1;
        break;
    case DEVICE_CORE_CHECK:
        ret = rpmsg_send(ept, &protocol_data, len);
        if (ret < 0) SLAVE_DEBUG_E("rpmsg_send failed.\r\n");
        break;
    case CMD_AUDIO_PROCESS:
    {
        SLAVE_DEBUG_I("Audio data received, length=%d\r\n", protocol_data.length);
        int16_t fft_data[FFT_SIZE * 2] = { 0 };
        int16_t fft_mag[FFT_SIZE / 2] = { 0 };
        int samples = protocol_data.length / 2;
        if (samples > FFT_SIZE) samples = FFT_SIZE;
        memcpy(fft_data, protocol_data.data, samples * 2);
        fft_q15(fft_data, FFT_SIZE);
        calc_magnitude(fft_data, FFT_SIZE, fft_mag);
        memcpy(protocol_data.data, fft_mag, 64 * sizeof(int16_t));
        protocol_data.length = 64 * sizeof(int16_t);
        ret = rpmsg_send(ept, &protocol_data, len);
        if (ret < 0) SLAVE_DEBUG_E("rpmsg_send audio result failed.\r\n");
        SLAVE_DEBUG_I("Audio result sent back.\r\n");
        break;
    }
    case CMD_DOA_PROCESS:
    {
        SLAVE_DEBUG_I("DOA hotmap received, length=%d\n", protocol_data.length);
        if (protocol_data.length >= 256) {
            uint8_t* hotmap = (uint8_t*)protocol_data.data;
#define DOA_MAX_PEAKS 4
            float angles[DOA_MAX_PEAKS];
            int peak_count = 0;
            uint8_t threshold = 100;
            for (int y = 1; y < 15 && peak_count < DOA_MAX_PEAKS; y++) {
                for (int x = 1; x < 15 && peak_count < DOA_MAX_PEAKS; x++) {
                    uint8_t val = hotmap[y * 16 + x];
                    if (val > threshold &&
                        val >= hotmap[(y - 1) * 16 + x] && val >= hotmap[(y + 1) * 16 + x] &&
                        val >= hotmap[y * 16 + (x - 1)] && val >= hotmap[y * 16 + (x + 1)]) {
                        angles[peak_count++] = (float)x / 16.0f * 360.0f;
                    }
                }
            }
            memcpy(protocol_data.data, &peak_count, sizeof(int));
            memcpy(protocol_data.data + sizeof(int), angles, peak_count * sizeof(float));
            protocol_data.length = sizeof(int) + peak_count * sizeof(float);
        }
        else {
            protocol_data.length = 0;
        }
        ret = rpmsg_send(ept, &protocol_data, len);
        if (ret < 0) SLAVE_DEBUG_E("rpmsg_send DOA result failed.\n");
        break;
    }
    default:
        break;
    }
    return RPMSG_SUCCESS;
}

static void rpmsg_service_unbind(struct rpmsg_endpoint* ept)
{
    (void)ept;
    SLAVE_DEBUG_I("Unexpected remote endpoint destroy.\r\n");
    shutdown_req = 1;
}

static int FRpmsgEchoApp(struct rpmsg_device* rdev, void* priv)
{
    struct rpmsg_endpoint lept;
    shutdown_req = 0;
    SLAVE_DEBUG_I("Try to create rpmsg endpoint.\r\n");
    if (rpmsg_create_ept(&lept, rdev, RPMSG_SERVICE_NAME, 0, RPMSG_ADDR_ANY, rpmsg_endpoint_cb, rpmsg_service_unbind)) {
        SLAVE_DEBUG_E("Failed to create endpoint.\r\n"); return -1;
    }
    SLAVE_DEBUG_I("Successfully created rpmsg endpoint.\r\n");
    while (1) {
        platform_poll(priv);
        if (shutdown_req || rproc_get_stop_flag()) {
            rproc_clear_stop_flag();
            break;
        }
    }
    rpmsg_destroy_ept(&lept);
    return 0;
}

int slave_init(void)
{
    init_system();
    if (!platform_create_proc(&remoteproc_slave_00, &slave_00_priv, &kick_driver_00)) { SLAVE_DEBUG_E("Failed to create remoteproc.\r\n"); return -1; }
    remoteproc_slave_00.rsc_table = &resources;
    if (platform_setup_src_table(&remoteproc_slave_00, remoteproc_slave_00.rsc_table)) { SLAVE_DEBUG_E("Failed to setup src table.\r\n"); return -1; }
    if (platform_setup_share_mems(&remoteproc_slave_00)) { SLAVE_DEBUG_E("Failed to setup shared memory.\r\n"); return -1; }
    rpdev_slave_00 = platform_create_rpmsg_vdev(&remoteproc_slave_00, 0, VIRTIO_DEV_SLAVE, NULL, NULL);
    if (!rpdev_slave_00) { SLAVE_DEBUG_E("Failed to create rpmsg vdev.\r\n"); return -1; }
    return 0;
}

int slave00_rpmsg_echo_process(void)
{
    if (!slave_init()) FRpmsgEchoApp(rpdev_slave_00, &remoteproc_slave_00);
    platform_cleanup(&remoteproc_slave_00);
    FPsciCpuOff();
    return 0;
}
