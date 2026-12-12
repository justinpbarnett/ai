#ifndef DEMO_METAL_FFMPEG_PIPE_H
#define DEMO_METAL_FFMPEG_PIPE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

typedef enum {
    DM_CODEC_H264 = 0,
    DM_CODEC_HEVC10 = 1,
    DM_CODEC_PRORES4444 = 2
} DmCodec;

typedef struct {
    int fd;
    pid_t pid;
    int width;
    int height;
    bool is_16bit;
    bool is_nv12;
} DmFfmpegPipe;

bool dm_ffmpeg_open(
    DmFfmpegPipe *pipe_out,
    int width,
    int height,
    int fps,
    DmCodec codec,
    bool input_nv12,
    bool hdr_pq,
    const char *out_path,
    const char *audio_wav_path,
    char *err_buf,
    size_t err_buf_len
);

bool dm_ffmpeg_write_frame(DmFfmpegPipe *p, const void *pixels, size_t byte_len);
int dm_ffmpeg_close(DmFfmpegPipe *p);

#endif /* DEMO_METAL_FFMPEG_PIPE_H */
