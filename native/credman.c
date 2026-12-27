/* Windows Credential Manager, for src/secrets/credential_manager.blood. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wincred.h>

/* Names are NUL-terminated UTF-8. */
static int widen(const char *text, wchar_t *out, int cap) {
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, out, cap) > 0;
}

/* Returns 0, or the Windows error code. */
unsigned bb_credman_store(const char *target, const char *user, const unsigned char *secret, size_t len) {
    wchar_t wide_target[1024], wide_user[512];
    CREDENTIALW entry = {0};
    if (!widen(target, wide_target, 1024) || !widen(user, wide_user, 512)) return ERROR_INVALID_PARAMETER;
    if (len > CRED_MAX_CREDENTIAL_BLOB_SIZE) return ERROR_INVALID_PARAMETER;
    entry.Type = CRED_TYPE_GENERIC;
    entry.TargetName = wide_target;
    entry.UserName = wide_user;
    entry.CredentialBlob = (LPBYTE)secret;
    entry.CredentialBlobSize = (DWORD)len;
    entry.Persist = CRED_PERSIST_LOCAL_MACHINE;
    return CredWriteW(&entry, 0) ? 0 : GetLastError();
}

/* Copies the secret into out and its length into *len. Returns 0, or the Windows error code. */
unsigned bb_credman_read(const char *target, unsigned char *out, size_t cap, unsigned long long *len) {
    wchar_t wide_target[1024];
    PCREDENTIALW entry;
    unsigned code = 0;
    *len = 0;
    if (!widen(target, wide_target, 1024)) return ERROR_INVALID_PARAMETER;
    if (!CredReadW(wide_target, CRED_TYPE_GENERIC, 0, &entry)) return GetLastError();
    if (entry->CredentialBlobSize > cap) {
        code = ERROR_INSUFFICIENT_BUFFER;
    } else {
        memcpy(out, entry->CredentialBlob, entry->CredentialBlobSize);
        *len = entry->CredentialBlobSize;
    }
    SecureZeroMemory(entry->CredentialBlob, entry->CredentialBlobSize);
    CredFree(entry);
    return code;
}

unsigned bb_credman_delete(const char *target) {
    wchar_t wide_target[1024];
    if (!widen(target, wide_target, 1024)) return ERROR_INVALID_PARAMETER;
    return CredDeleteW(wide_target, CRED_TYPE_GENERIC, 0) ? 0 : GetLastError();
}
