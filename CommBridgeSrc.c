#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/ioctl.h>
#include <linux/rpmsg.h>
#include <errno.h>

#define MAX_DATA_LENGTH 512
#define CMD_AUDIO_PROCESS     0x0004U

typedef struct {
    uint32_t command;
    uint16_t length;
    char data[MAX_DATA_LENGTH];
} data_packet;

static ssize_t write_full(int fd, void* buf, size_t count)
{
    ssize_t ret = 0, total = 0;
    while (count) {
        ret = write(fd, buf, count);
        if (ret < 0) { if (errno == EINTR) continue; break; }
        count -= ret; buf += ret; total += ret;
    }
    return total;
}

static ssize_t read_full(int fd, void* buf, size_t count)
{
    ssize_t res;
    do { res = read(fd, buf, count); } while (res < 0 && errno == EINTR);
    if ((res < 0 && errno == EAGAIN)) return 0;
    if (res < 0) return -1;
    return res;
}

int main(int argc, char** argv)
{
    int ctrl_fd, rpmsg_fd, ret;
    struct rpmsg_endpoint_info eptinfo;
    data_packet send_data, recv_data;
    int16_t audio_samples[256];
    int num_samples;

    ctrl_fd = open("/dev/rpmsg_ctrl0", O_RDWR);
    if (ctrl_fd < 0) { perror("open rpmsg_ctrl0 failed"); return 1; }

    memcpy(eptinfo.name, "bridge", 32);
    eptinfo.src = 0; eptinfo.dst = 0;
    ret = ioctl(ctrl_fd, RPMSG_CREATE_EPT_IOCTL, &eptinfo);
    if (ret != 0) { perror("ioctl failed"); close(ctrl_fd); return 1; }

    rpmsg_fd = open("/dev/rpmsg0", O_RDWR);
    if (rpmsg_fd < 0) { perror("open rpmsg0 failed"); close(ctrl_fd); return 1; }

    if (fread(&num_samples, sizeof(int), 1, stdin) != 1) {
        close(rpmsg_fd); close(ctrl_fd); return 1;
    }
    if (num_samples > 256) num_samples = 256;

    if (fread(audio_samples, sizeof(int16_t), num_samples, stdin) != (size_t)num_samples) {
        close(rpmsg_fd); close(ctrl_fd); return 1;
    }

    send_data.command = CMD_AUDIO_PROCESS;
    send_data.length = num_samples * sizeof(int16_t);
    memcpy(send_data.data, audio_samples, send_data.length);
    ret = write_full(rpmsg_fd, &send_data, sizeof(data_packet));
    if (ret < 0) { close(rpmsg_fd); close(ctrl_fd); return 1; }

    memset(&recv_data, 0, sizeof(data_packet));
    ret = read_full(rpmsg_fd, &recv_data, sizeof(data_packet));
    if (ret < 0) { close(rpmsg_fd); close(ctrl_fd); return 1; }

    fwrite(recv_data.data, 1, recv_data.length, stdout);
    fflush(stdout);

    close(rpmsg_fd);
    close(ctrl_fd);
    return 0;
}
