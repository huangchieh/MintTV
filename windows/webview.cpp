// Thin STA bridge for the WebView2 SDK. Qt owns the message loop. All calls
// and callbacks stay on the UI thread. No Python callback survives a retune.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <WebView2.h>
#include <functional>
#include <memory>
#include <new>
#include <string>
#include "minttv_iids.h"

namespace {
template<class Interface, class A, class B>
class Completion final : public Interface {
    ULONG references = 1;
    std::function<void(A,B)> call;
public:
    explicit Completion(std::function<void(A,B)> f) : call(std::move(f)) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void **out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid != IID_IUnknown && iid != __uuidof(Interface)) return E_NOINTERFACE;
        *out = static_cast<Interface*>(this);
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++references; }
    ULONG STDMETHODCALLTYPE Release() override {
        ULONG left = --references;
        if (!left) delete this;
        return left;
    }
    HRESULT STDMETHODCALLTYPE Invoke(A a, B b) override {
        try { call(a,b); } catch (...) { return E_FAIL; }
        return S_OK;
    }
};

template<class I, class A, class B, class F, class Register>
HRESULT install(F f, Register reg) {
    auto *handler = new Completion<I,A,B>(std::move(f));
    const auto hr = reg(handler);
    handler->Release();
    return hr;
}

class View : public std::enable_shared_from_this<View> {
    HWND parent;
    std::wstring url;
    ICoreWebView2Controller *control = nullptr;
    ICoreWebView2_8 *web = nullptr;
    bool pending = false;
    bool broken = false;
    std::wstring result;
public:
    View(HWND host, LPCWSTR start) : parent(host), url(start) {}
    ~View() {
        if (web) web->put_IsMuted(TRUE);
        if (control) control->Close();
        if (web) web->Release();
        if (control) control->Release();
    }

    HRESULT start(LPCWSTR profile) {
        return install<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler, HRESULT,
                       ICoreWebView2Environment*>(
            [weak=weak_from_this()](HRESULT hr, ICoreWebView2Environment *env) {
                if (auto self = weak.lock()) {
                    if (FAILED(hr) || !env || FAILED(self->attach(env))) self->broken = true;
                }
            },
            [&](auto *handler) {
                return CreateCoreWebView2EnvironmentWithOptions(nullptr, profile, nullptr, handler);
            });
    }

    HRESULT attach(ICoreWebView2Environment *env) {
        return install<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler, HRESULT,
                       ICoreWebView2Controller*>(
            [weak=weak_from_this()](HRESULT hr, ICoreWebView2Controller *controller) {
                if (auto self = weak.lock()) {
                    if (FAILED(hr) || !controller || FAILED(self->configure(controller))) self->broken = true;
                } else if (controller) {
                    controller->Close();
                }
            }, [&](auto *handler) { return env->CreateCoreWebView2Controller(parent, handler); });
    }

    HRESULT configure(ICoreWebView2Controller *controller) {
        control = controller;
        control->AddRef();
        ICoreWebView2 *base = nullptr;
        HRESULT hr = control->get_CoreWebView2(&base);
        if (FAILED(hr) || !base) return E_FAIL;
        hr = base->QueryInterface(__uuidof(ICoreWebView2_8), reinterpret_cast<void**>(&web));
        base->Release();
        // Do not navigate if this runtime cannot guarantee muted background playback.
        if (FAILED(hr) || !web || !mute(true)) return E_FAIL;
        ICoreWebView2Settings *settings = nullptr;
        if (SUCCEEDED(web->get_Settings(&settings)) && settings) {
            settings->put_AreDefaultContextMenusEnabled(FALSE);
            settings->put_IsStatusBarEnabled(FALSE);
            settings->put_AreDevToolsEnabled(FALSE);
            settings->put_IsZoomControlEnabled(FALSE);
            settings->put_IsWebMessageEnabled(FALSE);
            settings->put_AreHostObjectsAllowed(FALSE);
            settings->put_AreDefaultScriptDialogsEnabled(FALSE);
            settings->Release();
        }
        // The packaged catalogue supplies the starting URL. Restrict top-level
        // navigations to that HTTPS origin. Frames and media use their usual CDNs.
        const auto end = url.find(L'/', 8);
        if (end == std::wstring::npos || end <= 8 || wcsncmp(url.c_str(), L"https://", 8))
            return E_INVALIDARG;
        const std::wstring origin(url.data(), end + 1);
        EventRegistrationToken token{};
        hr = install<ICoreWebView2NavigationStartingEventHandler, ICoreWebView2*,
                     ICoreWebView2NavigationStartingEventArgs*>(
            [origin](auto*, auto *args) {
                LPWSTR next = nullptr;
                if (FAILED(args->get_Uri(&next)) || !next || wcsncmp(next, origin.c_str(), origin.size()))
                    args->put_Cancel(TRUE);
                CoTaskMemFree(next);
            }, [&](auto *handler) { return web->add_NavigationStarting(handler, &token); });
        if (FAILED(hr)) return hr;
        hr = install<ICoreWebView2NewWindowRequestedEventHandler, ICoreWebView2*,
                     ICoreWebView2NewWindowRequestedEventArgs*>(
            [](auto*, auto *args) { args->put_Handled(TRUE); },
            [&](auto *handler) { return web->add_NewWindowRequested(handler, &token); });
        if (FAILED(hr)) return hr;
        hr = install<ICoreWebView2PermissionRequestedEventHandler, ICoreWebView2*,
                     ICoreWebView2PermissionRequestedEventArgs*>(
            [](auto*, auto *args) { args->put_State(COREWEBVIEW2_PERMISSION_STATE_DENY); },
            [&](auto *handler) { return web->add_PermissionRequested(handler, &token); });
        if (FAILED(hr)) return hr;
        hr = install<ICoreWebView2DownloadStartingEventHandler, ICoreWebView2*,
                     ICoreWebView2DownloadStartingEventArgs*>(
            [](auto*, auto *args) { args->put_Cancel(TRUE); args->put_Handled(TRUE); },
            [&](auto *handler) { return web->add_DownloadStarting(handler, &token); });
        if (FAILED(hr)) return hr;
        resize();
        if (FAILED(control->put_IsVisible(TRUE))) return E_FAIL;
        return web->Navigate(url.c_str());
    }

    void resize() {
        RECT rect{};
        if (control && GetClientRect(parent, &rect)) {
            control->put_Bounds(rect);
            control->NotifyParentWindowPositionChanged();
        }
    }

    bool mute(bool muted) {
        return web && SUCCEEDED(web->put_IsMuted(muted ? TRUE : FALSE));
    }

    // Queue this even when a status poll is in flight. The paused video stays
    // in its own compositor surface, including on hardware-accelerated pages.
    void pause_picture() {
        if (web) web->ExecuteScript(
            L"document.querySelector('video[data-minttv-main]')?.[Symbol.for('minttv.hold')]?.()", nullptr);
    }

    int poll(LPCWSTR script, LPWSTR output, size_t count) {
        if (broken) return -1;
        if (!web) return 0;
        int ready = 0;
        if (!result.empty()) {
            if (result.size() >= count) return -1;
            wcscpy_s(output, count, result.c_str());
            result.clear();
            ready = 1;
        }
        if (script && *script && !pending) {
            pending = true;
            const HRESULT hr = install<ICoreWebView2ExecuteScriptCompletedHandler, HRESULT, LPCWSTR>(
                [weak=weak_from_this()](HRESULT status, LPCWSTR json) {
                    if (auto self = weak.lock()) {
                        self->pending = false;
                        if (SUCCEEDED(status) && json && wcslen(json) < 1024) self->result = json;
                    }
                }, [&](auto *handler) { return web->ExecuteScript(script, handler); });
            if (FAILED(hr)) return -1;
        }
        return ready;
    }
};
using Handle = std::shared_ptr<View>;
}

#define EXPORT extern "C" __declspec(dllexport)
EXPORT Handle* mt_create(HWND window, LPCWSTR profile, LPCWSTR url) {
    try {
        auto state = std::make_shared<View>(window, url);
        if (FAILED(state->start(profile))) return nullptr;
        return new Handle(std::move(state));
    } catch (...) { return nullptr; }
}
EXPORT int mt_poll(Handle *view, LPCWSTR script, LPWSTR output, unsigned capacity) {
    try { return (*view)->poll(script, output, capacity); } catch (...) { return -1; }
}
EXPORT void mt_resize(Handle *view) { (*view)->resize(); }
EXPORT int mt_mute(Handle *view, int mute) { return (*view)->mute(mute != 0) ? 1 : 0; }
EXPORT void mt_pause_picture(Handle *view) { (*view)->pause_picture(); }
EXPORT void mt_close(Handle *view) { delete view; }
