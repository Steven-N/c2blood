/* cenv/include/spawn.h: written by hand for the 32-bit target of the port. Constants and layouts follow macOS. */
#pragma once
#include <_types.h>
#include <sys/types.h>

typedef void *posix_spawnattr_t;
typedef void *posix_spawn_file_actions_t;

#define POSIX_SPAWN_RESETIDS      0x0001
#define POSIX_SPAWN_SETPGROUP     0x0002
#define POSIX_SPAWN_SETSIGDEF     0x0004
#define POSIX_SPAWN_SETSIGMASK    0x0008

int posix_spawn(
    pid_t *,
    const char *,
    const posix_spawn_file_actions_t *,
    const posix_spawnattr_t *,
    char *const *,
    char *const *
);
int posix_spawnp(
    pid_t *,
    const char *,
    const posix_spawn_file_actions_t *,
    const posix_spawnattr_t *,
    char *const *,
    char *const *
);
