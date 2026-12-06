"""Shared Windows/macOS shell; the local engine owns all durable state."""
import json
import threading
import sys
import webbrowser

WEBVIEW2_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'
MB_OK, MB_OKCANCEL, IDOK = 0x0, 0x1, 1
MB_ICONWARNING, MB_ICONINFORMATION, MB_SETFOREGROUND = 0x30, 0x40, 0x10000
MISSING_WEBVIEW2 = ('這台電腦缺少 Microsoft Edge WebView2 執行階段，CPhotos GPS 無法開啟視窗。\n\n'
                    '請到下列網址下載並安裝 WebView2 Runtime，再重新開啟 CPhotos GPS：\n' + WEBVIEW2_URL + '\n\n'
                    '按「確定」：這次先改用預設瀏覽器開啟。\n按「取消」：結束 CPhotos GPS。')
BROWSER_RUNNING = ('CPhotos GPS 已在預設瀏覽器開啟：\n{address}\n\n'
                   '使用期間請保留這個對話框。\n按「確定」結束 CPhotos GPS。')


def message_box(text, flags):
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, text, 'CPhotos GPS', flags | MB_SETFOREGROUND)


def edge_webview_ready():
    """Load the Windows backend first: without WebView2 pywebview falls back to
    Internet Explorer (a blank page) or fails to start, both without a message."""
    try:
        from webview import guilib
        return getattr(guilib.initialize('edgechromium'), 'renderer', None) == 'edgechromium'
    except Exception:
        return False


def browser_fallback(server, address, notify=message_box, open_url=webbrowser.open):
    """Serve the same local page in the default browser until the user ends the app."""
    if notify(MISSING_WEBVIEW2, MB_OKCANCEL | MB_ICONWARNING) != IDOK:
        return
    open_url(address)
    # The modal box stands in for the window; the server thread keeps serving behind it.
    notify(BROWSER_RUNNING.format(address=address), MB_OK | MB_ICONINFORMATION)


def run(server, address):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if sys.platform == 'win32' and not edge_webview_ready():
            return browser_fallback(server, address)
        shown = threading.Event()
        try:
            show_window(server, address, shown)
        except Exception:
            # Fall back only when no window ever showed the page; never after the user used it.
            if sys.platform != 'win32' or shown.is_set():
                raise
            server.app.desktop = False  # A normal browser gets the stricter page policy.
            browser_fallback(server, address)
    finally:
        server.shutdown()


def show_window(server, address, shown):
    import webview
    from webview.dom import DOMEventHandler

    class API:
        def choose_folder(self):
            if not window.get_current_url().startswith(address):
                raise PermissionError('Untrusted page')
            result = window.create_file_dialog(webview.FileDialog.FOLDER)
            return result[0] if result else None

    server.app.desktop = True
    window = webview.create_window('CPhotos GPS',address,js_api=API(),width=1280,height=820,
                                  min_size=(900,650),text_select=True)

    def loaded():
        if not window.get_current_url().startswith(address):
            return
        shown.set()
        element = window.dom.get_element('#drop-zone')
        if element is None:
            return
        def dropped(event):
            files = event.get('dataTransfer',{}).get('files',[])
            paths = [f['pywebviewFullPath'] for f in files if f.get('pywebviewFullPath')]
            if paths:
                window.run_js('addSources('+json.dumps(paths)+');')
        element.events.drop += DOMEventHandler(dropped,prevent_default=True)
        window.run_js("document.querySelector('#drop-zone strong').textContent='將照片資料夾拖到這裡';")

    window.events.loaded += loaded
    webview.start(gui='edgechromium' if sys.platform == 'win32' else None, private_mode=True)
