/* Crash-safe POSIX disk VFS ("c2disk") for pure-Blood SQLite backed by os_fs, os_clock, os_random. */
#include "sqlite3.h"
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define DISK_MAX_PATH 1024
#define SQLITE_UNIX_EPOCH_MS 210866760000000LL

typedef struct DiskFile {
    sqlite3_file base;
    int fd;
    int lock_level;
    int delete_on_close;
    int sync_dir;
    int last_errno;
    char path[DISK_MAX_PATH + 1];
} DiskFile;

static int sync_parent_dir(const char *path) {
    char dir[DISK_MAX_PATH + 1];
    const char *slash;
    size_t len;
    int dfd;
    int rc;

    if (!path || path[0] == '\0') return SQLITE_OK;
    slash = strrchr(path, '/');
    if (!slash) {
        dir[0] = '.';
        dir[1] = '\0';
    } else if (slash == path) {
        dir[0] = '/';
        dir[1] = '\0';
    } else {
        len = (size_t)(slash - path);
        if (len > DISK_MAX_PATH) return SQLITE_IOERR_DIR_FSYNC;
        memcpy(dir, path, len);
        dir[len] = '\0';
    }

    dfd = open(dir, O_RDONLY);
    if (dfd < 0) {
        if (errno == EACCES || errno == ENOENT || errno == ENOTSUP || errno == EINVAL) {
            return SQLITE_OK;
        }
        return SQLITE_IOERR_DIR_FSYNC;
    }
    do {
        rc = fsync(dfd);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) {
        int saved = errno;
        (void)close(dfd);
        if (saved == EINVAL || saved == EBADF || saved == ENOSYS ||
            saved == EOPNOTSUPP || saved == EROFS) {
            return SQLITE_OK;
        }
        return SQLITE_IOERR_DIR_FSYNC;
    }
    (void)close(dfd);
    return SQLITE_OK;
}

static int disk_close(sqlite3_file *f) {
    DiskFile *df = (DiskFile *)f;
    int rc = SQLITE_OK;

    if (df->fd >= 0) {
        if (df->lock_level != SQLITE_LOCK_NONE) {
            (void)flock(df->fd, LOCK_UN);
            df->lock_level = SQLITE_LOCK_NONE;
        }
        if (close(df->fd) != 0) {
            df->last_errno = errno;
            rc = SQLITE_IOERR_CLOSE;
        }
        df->fd = -1;
    }
    if (df->delete_on_close && df->path[0] != '\0') {
        (void)unlink(df->path);
        df->delete_on_close = 0;
    }
    df->base.pMethods = NULL;
    return rc;
}

static int disk_read(sqlite3_file *f, void *buf, int amt, sqlite3_int64 off) {
    DiskFile *df = (DiskFile *)f;
    unsigned char *dst = (unsigned char *)buf;
    int got = 0;

    if (amt <= 0) return SQLITE_OK;
    if (off < 0) return SQLITE_IOERR_READ;
    while (got < amt) {
        ssize_t n = pread(df->fd, dst + got, (size_t)(amt - got), (off_t)(off + got));
        if (n > 0) {
            got += (int)n;
        } else if (n == 0) {
            break;
        } else {
            if (errno == EINTR) continue;
            df->last_errno = errno;
            return SQLITE_IOERR_READ;
        }
    }
    if (got < amt) {
        memset(dst + got, 0, (size_t)(amt - got));
        return SQLITE_IOERR_SHORT_READ;
    }
    return SQLITE_OK;
}

static int disk_write(sqlite3_file *f, const void *buf, int amt, sqlite3_int64 off) {
    DiskFile *df = (DiskFile *)f;
    const unsigned char *src = (const unsigned char *)buf;
    int sent = 0;

    if (amt <= 0) return SQLITE_OK;
    if (off < 0) return SQLITE_IOERR_WRITE;
    while (sent < amt) {
        ssize_t n = pwrite(df->fd, src + sent, (size_t)(amt - sent), (off_t)(off + sent));
        if (n > 0) {
            sent += (int)n;
        } else if (n == 0) {
            df->last_errno = ENOSPC;
            return SQLITE_FULL;
        } else {
            if (errno == EINTR) continue;
            df->last_errno = errno;
            if (errno == ENOSPC) return SQLITE_FULL;
            return SQLITE_IOERR_WRITE;
        }
    }
    return SQLITE_OK;
}

static int disk_truncate(sqlite3_file *f, sqlite3_int64 sz) {
    DiskFile *df = (DiskFile *)f;
    int rc;

    if (sz < 0) return SQLITE_IOERR_TRUNCATE;
    do {
        rc = ftruncate(df->fd, (off_t)sz);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) {
        df->last_errno = errno;
        return SQLITE_IOERR_TRUNCATE;
    }
    return SQLITE_OK;
}

static int disk_sync(sqlite3_file *f, int flags) {
    DiskFile *df = (DiskFile *)f;
    int rc;
    (void)flags;

    do {
        rc = fsync(df->fd);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) {
        df->last_errno = errno;
        return SQLITE_IOERR_FSYNC;
    }
    if (df->sync_dir) {
        int drc = sync_parent_dir(df->path);
        if (drc != SQLITE_OK) {
            df->last_errno = errno;
            return drc;
        }
        df->sync_dir = 0;
    }
    return SQLITE_OK;
}

static int disk_file_size(sqlite3_file *f, sqlite3_int64 *sz) {
    DiskFile *df = (DiskFile *)f;
    struct stat st;

    if (fstat(df->fd, &st) != 0) {
        df->last_errno = errno;
        return SQLITE_IOERR_FSTAT;
    }
    *sz = (sqlite3_int64)st.st_size;
    return SQLITE_OK;
}

static int disk_lock(sqlite3_file *f, int lock) {
    DiskFile *df = (DiskFile *)f;
    int rc;

    if (df->lock_level >= lock) return SQLITE_OK;
    if (lock == SQLITE_LOCK_SHARED) {
        do {
            rc = flock(df->fd, LOCK_SH | LOCK_NB);
        } while (rc < 0 && errno == EINTR);
        if (rc < 0) {
            df->last_errno = errno;
            if (errno == EWOULDBLOCK || errno == EAGAIN) return SQLITE_BUSY;
            return SQLITE_IOERR_RDLOCK;
        }
        df->lock_level = SQLITE_LOCK_SHARED;
        return SQLITE_OK;
    }
    if (df->lock_level < SQLITE_LOCK_RESERVED) {
        do {
            rc = flock(df->fd, LOCK_EX | LOCK_NB);
        } while (rc < 0 && errno == EINTR);
        if (rc < 0) {
            df->last_errno = errno;
            if (errno == EWOULDBLOCK || errno == EAGAIN) return SQLITE_BUSY;
            return SQLITE_IOERR_LOCK;
        }
    }
    df->lock_level = lock;
    return SQLITE_OK;
}

static int disk_unlock(sqlite3_file *f, int lock) {
    DiskFile *df = (DiskFile *)f;
    int rc;

    if (df->lock_level <= lock) return SQLITE_OK;
    if (lock == SQLITE_LOCK_SHARED) {
        if (df->lock_level >= SQLITE_LOCK_RESERVED) {
            do {
                rc = flock(df->fd, LOCK_SH | LOCK_NB);
            } while (rc < 0 && errno == EINTR);
            if (rc < 0) {
                df->last_errno = errno;
                return SQLITE_IOERR_UNLOCK;
            }
        }
        df->lock_level = SQLITE_LOCK_SHARED;
        return SQLITE_OK;
    }
    do {
        rc = flock(df->fd, LOCK_UN);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) {
        df->last_errno = errno;
        return SQLITE_IOERR_UNLOCK;
    }
    df->lock_level = SQLITE_LOCK_NONE;
    return SQLITE_OK;
}

static int disk_check_reserved_lock(sqlite3_file *f, int *out) {
    DiskFile *df = (DiskFile *)f;

    if (df->lock_level >= SQLITE_LOCK_RESERVED) {
        *out = 1;
        return SQLITE_OK;
    }
    if (df->lock_level == SQLITE_LOCK_NONE) {
        if (flock(df->fd, LOCK_EX | LOCK_NB) == 0) {
            (void)flock(df->fd, LOCK_UN);
            *out = 0;
        } else if (errno == EWOULDBLOCK || errno == EAGAIN) {
            *out = 1;
        } else {
            *out = 0;
        }
        return SQLITE_OK;
    }
    *out = 0;
    return SQLITE_OK;
}

static int disk_file_ctrl(sqlite3_file *f, int op, void *arg) {
    DiskFile *df = (DiskFile *)f;

    switch (op) {
        case SQLITE_FCNTL_LOCKSTATE:
            *(int *)arg = df->lock_level;
            return SQLITE_OK;
        case SQLITE_FCNTL_LAST_ERRNO:
            *(int *)arg = df->last_errno;
            return SQLITE_OK;
        case SQLITE_FCNTL_SIZE_HINT:
            return SQLITE_OK;
        case SQLITE_FCNTL_SYNC:
        case SQLITE_FCNTL_COMMIT_PHASETWO:
        default:
            return SQLITE_NOTFOUND;
    }
}

static int disk_sector_size(sqlite3_file *f) {
    (void)f;
    return 4096;
}

static int disk_dev_chars(sqlite3_file *f) {
    (void)f;
    return 0;
}

static const sqlite3_io_methods disk_io = {
    1,
    disk_close,
    disk_read,
    disk_write,
    disk_truncate,
    disk_sync,
    disk_file_size,
    disk_lock,
    disk_unlock,
    disk_check_reserved_lock,
    disk_file_ctrl,
    disk_sector_size,
    disk_dev_chars,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL
};

static int open_temp_file(DiskFile *df) {
    static const char hex[] = "0123456789abcdef";
    static unsigned int fallback_seq = 0;
    const char *prefix;
    size_t plen;
    int attempt;

    if (access("/tmp", R_OK | W_OK) == 0) {
        prefix = "/tmp/c2sqlite_";
    } else if (access("/", R_OK | W_OK) == 0) {
        prefix = "/c2sqlite_";
    } else {
        prefix = "c2sqlite_";
    }
    plen = strlen(prefix);
    if (plen + 20 > DISK_MAX_PATH) return -1;

    for (attempt = 0; attempt < 16; attempt++) {
        unsigned char rnd[8];
        size_t pos = plen;
        int i;
        int fd;

        if (getentropy(rnd, sizeof(rnd)) != 0) {
            unsigned int seq = ++fallback_seq;
            for (i = 0; i < 8; i++) rnd[i] = (unsigned char)((seq >> ((i & 3) * 8)) ^ (unsigned int)(i * 37));
        }
        memcpy(df->path, prefix, plen);
        for (i = 0; i < 8; i++) {
            df->path[pos++] = hex[(rnd[i] >> 4) & 0x0f];
            df->path[pos++] = hex[rnd[i] & 0x0f];
        }
        memcpy(df->path + pos, ".tmp", 5);

        fd = open(df->path, O_RDWR | O_CREAT | O_EXCL, 0644);
        if (fd >= 0) return fd;
        if (errno != EEXIST) break;
    }
    df->path[0] = '\0';
    return -1;
}

static int vfs_open(
    sqlite3_vfs *v,
    sqlite3_filename name,
    sqlite3_file *f,
    int flags,
    int *out_flags
) {
    DiskFile *df = (DiskFile *)f;
    int is_readonly = (flags & SQLITE_OPEN_READONLY) != 0;
    int is_readwrite = (flags & SQLITE_OPEN_READWRITE) != 0;
    int is_create = (flags & SQLITE_OPEN_CREATE) != 0;
    int is_exclusive = (flags & SQLITE_OPEN_EXCLUSIVE) != 0;
    int is_delete = (flags & SQLITE_OPEN_DELETEONCLOSE) != 0;
    int oflags = 0;
    int out_f = flags;
    int fd;
    (void)v;

    memset(df, 0, sizeof(*df));
    df->fd = -1;

    if (!name || name[0] == '\0') {
        fd = open_temp_file(df);
        if (fd < 0) return SQLITE_CANTOPEN;
        df->fd = fd;
        df->delete_on_close = 1;
        df->sync_dir = 0;
        df->base.pMethods = &disk_io;
        if (out_flags) {
            *out_flags = (flags & ~SQLITE_OPEN_READONLY) | SQLITE_OPEN_READWRITE |
                         SQLITE_OPEN_CREATE | SQLITE_OPEN_DELETEONCLOSE;
        }
        return SQLITE_OK;
    }

    size_t nlen = strlen(name);
    if (nlen > DISK_MAX_PATH) return SQLITE_CANTOPEN_FULLPATH;
    memcpy(df->path, name, nlen + 1);

    if (is_readonly) {
        oflags = O_RDONLY;
    } else if (is_readwrite) {
        oflags = O_RDWR;
    } else {
        oflags = O_RDONLY;
    }
    if (is_create) oflags |= O_CREAT;
    if (is_exclusive && is_create) oflags |= O_EXCL;

    fd = open(df->path, oflags, 0644);
    if (fd < 0 && is_readwrite && !is_exclusive &&
        (flags & SQLITE_OPEN_MAIN_DB) != 0 &&
        (errno == EACCES || errno == EROFS)) {
        fd = open(df->path, O_RDONLY, 0);
        if (fd >= 0) {
            out_f = (flags & ~(SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE)) | SQLITE_OPEN_READONLY;
        }
    }
    if (fd < 0) return SQLITE_CANTOPEN;

    df->fd = fd;
    df->lock_level = SQLITE_LOCK_NONE;
    df->delete_on_close = is_delete ? 1 : 0;
    df->sync_dir = (is_create && !is_delete &&
        (flags & (SQLITE_OPEN_MAIN_DB | SQLITE_OPEN_MAIN_JOURNAL | SQLITE_OPEN_SUPER_JOURNAL)) != 0)
        ? 1 : 0;
    df->base.pMethods = &disk_io;
    if (out_flags) *out_flags = out_f;
    return SQLITE_OK;
}

static int vfs_delete(sqlite3_vfs *v, const char *name, int sync_dir) {
    (void)v;
    if (!name || name[0] == '\0') return SQLITE_IOERR_DELETE;
    if (unlink(name) != 0) {
        if (errno == ENOENT) return SQLITE_IOERR_DELETE_NOENT;
        return SQLITE_IOERR_DELETE;
    }
    if (sync_dir) return sync_parent_dir(name);
    return SQLITE_OK;
}

static int vfs_access(sqlite3_vfs *v, const char *name, int flags, int *out) {
    int amode = F_OK;
    (void)v;

    if (flags == SQLITE_ACCESS_READWRITE) {
        amode = R_OK | W_OK;
    } else if (flags == SQLITE_ACCESS_READ) {
        amode = R_OK;
    }
    *out = (name && access(name, amode) == 0) ? 1 : 0;
    return SQLITE_OK;
}

static int vfs_fullpathname(sqlite3_vfs *v, const char *in, int n, char *out) {
    size_t len;
    (void)v;

    if (!in || !out || n <= 0) return SQLITE_CANTOPEN_FULLPATH;
    len = strlen(in);
    if (len + 1 > (size_t)n) return SQLITE_CANTOPEN_FULLPATH;
    memcpy(out, in, len + 1);
    return SQLITE_OK;
}

static int vfs_randomness(sqlite3_vfs *v, int n, char *out) {
    int done = 0;
    (void)v;

    if (n <= 0 || !out) return 0;
    while (done < n) {
        int chunk = n - done;
        if (chunk > 256) chunk = 256;
        if (getentropy(out + done, (size_t)chunk) != 0) break;
        done += chunk;
    }
    return done;
}

static int vfs_sleep(sqlite3_vfs *v, int us) {
    (void)v;
    if (us > 0) (void)usleep((useconds_t)us);
    return us;
}

static int vfs_current_time_i64(sqlite3_vfs *v, sqlite3_int64 *out) {
    struct timespec ts;
    (void)v;

    if (clock_gettime(CLOCK_REALTIME, &ts) != 0) return SQLITE_ERROR;
    *out = (sqlite3_int64)ts.tv_sec * 1000LL +
           (sqlite3_int64)(ts.tv_nsec / 1000000L) +
           SQLITE_UNIX_EPOCH_MS;
    return SQLITE_OK;
}

static int vfs_current_time(sqlite3_vfs *v, double *out) {
    sqlite3_int64 t64 = 0;
    int rc = vfs_current_time_i64(v, &t64);

    if (rc != SQLITE_OK) return rc;
    *out = (double)t64 / 86400000.0;
    return SQLITE_OK;
}

static int vfs_get_last_error(sqlite3_vfs *v, int n, char *buf) {
    (void)v;
    if (n > 0 && buf) buf[0] = '\0';
    return 0;
}

static sqlite3_vfs disk_vfs = {
    2,
    (int)sizeof(DiskFile),
    DISK_MAX_PATH,
    NULL,
    "c2disk",
    NULL,
    vfs_open,
    vfs_delete,
    vfs_access,
    vfs_fullpathname,
    NULL,
    NULL,
    NULL,
    NULL,
    vfs_randomness,
    vfs_sleep,
    vfs_current_time,
    vfs_get_last_error,
    vfs_current_time_i64,
    NULL,
    NULL,
    NULL
};

int sqlite3_os_init(void) {
    return sqlite3_vfs_register(&disk_vfs, 1);
}

int sqlite3_os_end(void) {
    return SQLITE_OK;
}
