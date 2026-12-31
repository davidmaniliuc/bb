/* Windows user idle time, for src/platform/idle.blood. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

/* Writes milliseconds since the last keyboard or mouse input into *ms. Returns 1 on success, 0 on failure. */
unsigned bb_win_idle_ms(unsigned long long *ms) {
    LASTINPUTINFO info = {0};
    info.cbSize = sizeof(info);
    if (!GetLastInputInfo(&info)) {
        *ms = 0;
        return 0;
    }
    *ms = (unsigned long long)(DWORD)(GetTickCount() - info.dwTime);
    return 1;
}
