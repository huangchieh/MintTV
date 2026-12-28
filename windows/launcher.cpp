// MintTV launcher. The embedded CPython runtime and its ._pth live next to this EXE.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <objbase.h>
#include <shellapi.h>
#include <string>
#include <vector>

static int failure(const wchar_t *message) {
    MessageBoxW(nullptr, message, L"MintTV", MB_ICONERROR | MB_OK);
    return 1;
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    wchar_t file[32768];
    const DWORD length = GetModuleFileNameW(nullptr, file, ARRAYSIZE(file));
    if (!length || length >= ARRAYSIZE(file)) return 1;
    const std::wstring path(file, length);
    const auto root = path.substr(0, path.rfind(L'\\'));
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    AddDllDirectory((root + L"\\PySide6").c_str());
    AddDllDirectory((root + L"\\shiboken6").c_str());
    // python-mpv uses ctypes.util.find_library, which checks PATH on Windows.
    DWORD count = GetEnvironmentVariableW(L"PATH", nullptr, 0);
    std::wstring search(count, L'\0');
    if (count) GetEnvironmentVariableW(L"PATH", search.data(), count);
    SetEnvironmentVariableW(L"PATH", (root + L";" + search).c_str());
    SetEnvironmentVariableW(L"QT_PLUGIN_PATH", (root + L"\\PySide6\\plugins").c_str());
    SetEnvironmentVariableW(L"QT_QPA_PLATFORM_PLUGIN_PATH", nullptr);

    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return 1;
    bool cli = false;
    for (int i = 1; i < argc; ++i) {
        std::wstring opt(argv[i]);
        if (opt == L"--version" || opt == L"--help" || opt == L"-h" ||
            opt == L"--init-config" || opt == L"--check-env" || opt == L"--playback-stats" ||
            opt == L"--list-channels" || opt == L"--enable-autostart" ||
            opt == L"--generate-desktop" || opt.find(L"--import-playlist") == 0) cli = true;
    }
    if (cli) AttachConsole(ATTACH_PARENT_PROCESS);
    HANDLE guard = nullptr;
    if (!cli) {
        guard = CreateMutexW(nullptr, FALSE, L"Local\\MintTV-Player");
        if (guard && GetLastError() == ERROR_ALREADY_EXISTS) {
            HWND hwnd = FindWindowW(nullptr, L"MintTV");
            if (hwnd) {
                if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
            }
            CloseHandle(guard);
            LocalFree(argv);
            return 0;
        }
    }

    const auto runtime = LoadLibraryExW((root + L"\\python314.dll").c_str(), nullptr,
                                         LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR);
    using Main = int (*)(int, wchar_t **);
    auto start = runtime ? reinterpret_cast<Main>(GetProcAddress(runtime, "Py_Main")) : nullptr;
    if (!start) return failure(L"无法加载随附的 Python 运行库，请重新安装 MintTV。");

    wchar_t isolated[] = L"-I", readonly[] = L"-B", option[] = L"-X", utf8[] = L"utf8";
    wchar_t module[] = L"-m", entry[] = L"minttv.application";
    std::vector<wchar_t*> args{file, isolated, readonly, option, utf8, module, entry};
    for (int i = 1; i < argc; ++i) args.push_back(argv[i]);
    // WebView2 requires a single-threaded apartment on the Qt message thread.
    const HRESULT com = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    const int result = start(static_cast<int>(args.size()), args.data());
    if (SUCCEEDED(com)) CoUninitialize();
    LocalFree(argv);
    if (guard) CloseHandle(guard);
    if (!cli && result != 0)
        return failure(L"MintTV 未能正常启动。请检查安装文件和 %LOCALAPPDATA%\\MintTV\\minttv.log。");
    return result;
}
