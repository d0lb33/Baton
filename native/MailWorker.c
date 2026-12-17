// Only the app's entry points can run under this Keychain identity.
#include <Python.h>
#include <Security/Security.h>
#include <mach-o/dyld.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

static void check(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

// A copied helper must not accept replacement Python sources from an unsigned bundle.
static int trusted(const char *exe) {
    SecCodeRef self = NULL;
    SecStaticCodeRef worker = NULL, app = NULL;
    CFDictionaryRef info = NULL;
    SecRequirementRef requirement = NULL;
    CFURLRef url = NULL;
    CFStringRef expr = NULL;
    int ok = 0;
    char bundle[PATH_MAX];
    strcpy(bundle, exe);
    for (int i = 0; i < 3; i++) {
        char *end = strrchr(bundle, '/');
        if (!end) return 0;
        *end = 0;
    }
    if (SecCodeCopySelf(0, &self) || SecCodeCopyStaticCode(self, 0, &worker) ||
        SecCodeCopySigningInformation(worker, kSecCSSigningInformation, &info)) goto done;
    CFStringRef team = CFDictionaryGetValue(info, kSecCodeInfoTeamIdentifier);
    if (!team) { ok = 1; goto done; } // local ad hoc test build
    expr = CFStringCreateWithFormat(NULL, NULL, CFSTR("anchor apple generic and identifier \"com.d0lb33.exchange-mail\" and certificate leaf[subject.OU] = \"%@\""), team);
    url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)bundle, strlen(bundle), true);
    if (!url || !expr || SecRequirementCreateWithString(expr, 0, &requirement) ||
        SecStaticCodeCreateWithPath(url, 0, &app)) goto done;
    ok = SecStaticCodeCheckValidity(app, kSecCSStrictValidate, requirement) == errSecSuccess;
done:
    if (url) CFRelease(url);
    if (expr) CFRelease(expr);
    if (info) CFRelease(info);
    if (app) CFRelease(app);
    if (worker) CFRelease(worker);
    if (self) CFRelease(self);
    if (requirement) CFRelease(requirement);
    return ok;
}

int main(int argc, char **argv) {
    int i = 1;
    if (i < argc && !strcmp(argv[i], "-I")) i++;
    if (i < argc && !strcmp(argv[i], "-B")) i++;
    if (i + 1 >= argc || strcmp(argv[i], "-m")) return 64;
    const char *module = argv[++i];
    if (strcmp(module, "mail_cli") && strcmp(module, "exchange_mail.desktop") &&
        strcmp(module, "exchange_mail.desktop_update") && strcmp(module, "exchange_mail.mcp_relay") &&
        strcmp(module, "exchange_mail.sync_service")) return 64;

    char path[PATH_MAX], exe[PATH_MAX], home[PATH_MAX];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size) || !realpath(path, exe)) return 70;
    strcpy(path, exe);
    char *dir = strrchr(path, '/');
    if (!dir || (dir - path) + sizeof("/../Resources/python") > sizeof(path)) return 70;
    strcpy(dir, "/../Resources/python");
    if (!realpath(path, home) || !trusted(exe)) return 70;

    // The isolated interpreter otherwise defaults to the C locale. Swift
    // sends UTF-8 JSON, and host configuration files may contain Unicode too.
    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    check(Py_PreInitialize(&preconfig));

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.write_bytecode = 0;
    config.parse_argv = 0;
    config.site_import = 0;
    check(PyConfig_SetBytesString(&config, &config.home, home));
    check(PyConfig_SetBytesString(&config, &config.executable, exe));
    check(PyConfig_SetBytesString(&config, &config.run_module, module));
    check(PyConfig_SetBytesArgv(&config, argc - i, argv + i));
    config.module_search_paths_set = 1;
    const char *dirs[] = {"", "/lib-dynload", "/site-packages", NULL};
    for (int j = 0; dirs[j]; j++) {
        if (snprintf(path, sizeof(path), "%s/lib/python3.13%s", home, dirs[j]) >= sizeof(path)) return 70;
        wchar_t *wide = Py_DecodeLocale(path, NULL);
        if (!wide) return 70;
        check(PyWideStringList_Append(&config.module_search_paths, wide));
        PyMem_RawFree(wide);
    }
    check(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);
    return Py_RunMain();
}
