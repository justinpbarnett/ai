#include "ffmpeg_pipe.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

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
) {
    memset(pipe_out, 0, sizeof(*pipe_out));
    pipe_out->fd = -1;
    pipe_out->pid = -1;
    pipe_out->width = width;
    pipe_out->height = height;
    pipe_out->is_16bit = (codec == DM_CODEC_HEVC10 || codec == DM_CODEC_PRORES4444);
    pipe_out->is_nv12 = (input_nv12 && !pipe_out->is_16bit);

    if (!out_path || width <= 0 || height <= 0 || fps <= 0) {
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "invalid ffmpeg parameters");
        return false;
    }

    int fds[2];
    if (pipe(fds) != 0) {
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "pipe() failed: %s", strerror(errno));
        return false;
    }

    /* Mark write end CLOEXEC so child never inherits the parent's pipe write fd */
    (void)fcntl(fds[1], F_SETFD, FD_CLOEXEC);

    char size_str[64];
    char fps_str[32];
    snprintf(size_str, sizeof(size_str), "%dx%d", width, height);
    snprintf(fps_str, sizeof(fps_str), "%d", fps);

    bool is_4k = (width >= 3840 || height >= 2160);
    const char *pix_in = pipe_out->is_16bit ? "rgba64le" : (pipe_out->is_nv12 ? "nv12" : "rgba");

    const char *argv[64];
    int argc = 0;
    argv[argc++] = "ffmpeg";
    argv[argc++] = "-y";
    argv[argc++] = "-loglevel";
    argv[argc++] = "error";
    argv[argc++] = "-f";
    argv[argc++] = "rawvideo";
    argv[argc++] = "-pix_fmt";
    argv[argc++] = pix_in;
    argv[argc++] = "-s";
    argv[argc++] = size_str;
    argv[argc++] = "-r";
    argv[argc++] = fps_str;
    if (pipe_out->is_nv12) {
        argv[argc++] = "-color_range";
        argv[argc++] = "tv";
        argv[argc++] = "-colorspace";
        argv[argc++] = "bt709";
        argv[argc++] = "-color_primaries";
        argv[argc++] = "bt709";
        argv[argc++] = "-color_trc";
        argv[argc++] = "bt709";
    }
    argv[argc++] = "-i";
    argv[argc++] = "pipe:0";

    bool has_audio = (audio_wav_path && audio_wav_path[0] != '\0');
    if (has_audio) {
        argv[argc++] = "-i";
        argv[argc++] = audio_wav_path;
    }

    if (codec == DM_CODEC_H264) {
        argv[argc++] = "-c:v";
        argv[argc++] = "h264_videotoolbox";
        argv[argc++] = "-profile:v";
        argv[argc++] = "high";
        argv[argc++] = "-q:v";
        argv[argc++] = "68";
        argv[argc++] = "-maxrate";
        argv[argc++] = is_4k ? "35M" : "14M";
        argv[argc++] = "-bufsize";
        argv[argc++] = is_4k ? "70M" : "28M";
        argv[argc++] = "-pix_fmt";
        argv[argc++] = pipe_out->is_nv12 ? "nv12" : "yuv420p";
    } else if (codec == DM_CODEC_HEVC10) {
        argv[argc++] = "-c:v";
        argv[argc++] = "hevc_videotoolbox";
        argv[argc++] = "-profile:v";
        argv[argc++] = "main10";
        argv[argc++] = "-q:v";
        argv[argc++] = "68";
        argv[argc++] = "-pix_fmt";
        argv[argc++] = "p010le";
        argv[argc++] = "-tag:v";
        argv[argc++] = "hvc1";
        if (hdr_pq) {
            argv[argc++] = "-vf";
            argv[argc++] = "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv";
            argv[argc++] = "-color_range";
            argv[argc++] = "tv";
            argv[argc++] = "-colorspace";
            argv[argc++] = "bt2020nc";
            argv[argc++] = "-color_primaries";
            argv[argc++] = "bt2020";
            argv[argc++] = "-color_trc";
            argv[argc++] = "smpte2084";
            argv[argc++] = "-bsf:v";
            argv[argc++] = "hevc_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9";
        }
    } else {
        /* DM_CODEC_PRORES4444 */
        argv[argc++] = "-c:v";
        argv[argc++] = "prores_ks";
        argv[argc++] = "-profile:v";
        argv[argc++] = "4444";
        argv[argc++] = "-pix_fmt";
        argv[argc++] = "yuva444p10le";
    }

    if (has_audio) {
        if (codec == DM_CODEC_PRORES4444) {
            argv[argc++] = "-c:a";
            argv[argc++] = "pcm_s24le";
        } else {
            argv[argc++] = "-c:a";
            argv[argc++] = "aac";
            argv[argc++] = "-b:a";
            argv[argc++] = "192k";
        }
        argv[argc++] = "-shortest";
    }

    if (codec != DM_CODEC_PRORES4444) {
        argv[argc++] = "-movflags";
        argv[argc++] = "+faststart";
    }

    argv[argc++] = out_path;
    argv[argc] = NULL;

    /* Use posix_spawnp (NEVER fork() after Metal/CoreFoundation init on macOS) */
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0) {
        close(fds[0]);
        close(fds[1]);
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "posix_spawn_file_actions_init failed");
        return false;
    }
    posix_spawn_file_actions_adddup2(&actions, fds[0], STDIN_FILENO);
    posix_spawn_file_actions_addclose(&actions, fds[0]);
    posix_spawn_file_actions_addclose(&actions, fds[1]);

    pid_t pid = -1;
    int rc = posix_spawnp(&pid, "ffmpeg", &actions, NULL, (char *const *)argv, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(fds[0]);

    if (rc != 0) {
        close(fds[1]);
        if (err_buf && err_buf_len > 0) snprintf(err_buf, err_buf_len, "posix_spawnp(ffmpeg) failed: %s", strerror(rc));
        return false;
    }

    signal(SIGPIPE, SIG_IGN);
    pipe_out->fd = fds[1];
    pipe_out->pid = pid;
    return true;
}

bool dm_ffmpeg_write_frame(DmFfmpegPipe *p, const void *pixels, size_t byte_len) {
    if (!p || p->fd < 0 || !pixels) return false;
    /* Stage through a regular CPU stack buffer in 64 KB chunks so macOS XNU
     * pipe_write() never attempts kernel page-wiring (pipe_direct_write) on
     * Metal/IOKit-backed MTLResourceStorageModeShared VM pages. */
    uint8_t staging[65536];
    const uint8_t *ptr = (const uint8_t *)pixels;
    size_t remaining = byte_len;
    while (remaining > 0) {
        size_t chunk = remaining < sizeof(staging) ? remaining : sizeof(staging);
        memcpy(staging, ptr, chunk);
        size_t written = 0;
        while (written < chunk) {
            ssize_t n = write(p->fd, staging + written, chunk - written);
            if (n < 0) {
                if (errno == EINTR) continue;
                return false;
            }
            if (n == 0) return false;
            written += (size_t)n;
        }
        ptr += chunk;
        remaining -= chunk;
    }
    return true;
}

int dm_ffmpeg_close(DmFfmpegPipe *p) {
    if (!p) return -1;
    if (p->fd >= 0) {
        close(p->fd);
        p->fd = -1;
    }
    if (p->pid <= 0) return -1;
    int status = 0;
    while (waitpid(p->pid, &status, 0) < 0) {
        if (errno != EINTR) break;
    }
    p->pid = -1;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return -1;
}
