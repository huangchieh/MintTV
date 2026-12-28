/* A tiny arm64 launcher, linked only to libSystem and the bundled CPython.
 * Keep the public ABI declarations here so a Linux build needs no macOS SDK. */
typedef __SIZE_TYPE__ size_t;
typedef __WCHAR_TYPE__ wchar_t;
extern int _NSGetExecutablePath(char *, unsigned int *);
extern char *realpath(const char *, char *);
extern char *strrchr(const char *, int);
extern int snprintf(char *, size_t, const char *, ...);
extern void *calloc(size_t, size_t);
extern int puts(const char *);
extern wchar_t *Py_DecodeLocale(const char *, size_t *);
extern void Py_SetPath(const wchar_t *);
extern int Py_BytesMain(int, char **);

int main(int argc, char **argv) {
    char input[4096], exe[4096], paths[5 * 4096];
    unsigned int len = sizeof(input);
    if (_NSGetExecutablePath(input, &len) != 0 || !realpath(input, exe)) return 1;
    char *slash = strrchr(exe, '/');
    if (!slash) return 1;
    *slash = 0;
    slash = strrchr(exe, '/');
    if (!slash || strrchr(exe, ':')) {
        puts("Move MintTV.app to /Applications and launch it again.");
        return 1;
    }
    *slash = 0;  /* Contents */
    int n = snprintf(paths, sizeof(paths),
        "%s/Resources/python.zip:%s/Frameworks/lib-dynload:%s/Frameworks/packages:%s/Resources/app",
        exe, exe, exe, exe);
    if (n < 0 || (size_t)n >= sizeof(paths)) return 1;
    wchar_t *bundled = Py_DecodeLocale(paths, 0);
    if (!bundled) return 1;
    Py_SetPath(bundled);
    char **args = calloc((size_t)argc + 10, sizeof(*args));
    if (!args) return 1;
    int i = 0;
    args[i++] = argv[0];
    args[i++] = "-I";
    args[i++] = "-B";
    args[i++] = "-S";
    args[i++] = "-X";
    args[i++] = "utf8";
    args[i++] = "-c";
    args[i++] = "import mac_start; mac_start.run()";
    for (int j = 1; j < argc; ++j) args[i++] = argv[j];
    return Py_BytesMain(i, args);
}
