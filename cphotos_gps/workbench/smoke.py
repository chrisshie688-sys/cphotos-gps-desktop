"""Frozen-build checks on synthetic photos in an isolated temporary library."""
import json
import platform
import socket
import tempfile
import threading
import traceback
from pathlib import Path

from PIL import Image

from .. import __version__
from ..exiftool import ExifToolSession, resolve_exiftool
from ..indexer import MediaIndexer
from .server import Server, Workbench
from .store import Store
from .writer import DurableWriter
from .network import https_context


class EmptyCredentials:
    def get_password(self, *_):
        return None


def run(report_path):
    """Exit nonzero unless the packaged engine and native browser both work."""
    report_path = Path(report_path).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    result = {'version': __version__, 'platform': platform.system(), 'machine': platform.machine(), 'ok': False}
    try:
        # A TLS handshake sends no API key or Geocoding request and costs no quota.
        with socket.create_connection(('geocode.googleapis.com',443),timeout=12) as connection:
            with https_context().wrap_socket(connection,server_hostname='geocode.googleapis.com') as secure:
                assert secure.getpeercert()
        with tempfile.TemporaryDirectory(prefix='cphotos-smoke-') as directory:
            base = Path(directory)
            source = base / '旅行照片 空白路徑'
            source.mkdir()
            for name in ('參考照片.jpg', '待補照片.jpg'):
                exif = Image.Exif()
                exif[271], exif[272], exif[36867] = 'Test Camera', 'Synthetic', '2024:01:01 12:00:00'
                Image.new('RGB', (64, 48), (80, 100, 120)).save(source / name, exif=exif)
            Image.new('RGB', (64, 48)).save(source / 'Screenshot_2024.png')
            Image.new('RGB', (64, 48)).save(source / '來源未確認.jpg')
            store = Store(base / 'data')
            root_id = store.add_root(source)
            executable = resolve_exiftool()
            with ExifToolSession(executable) as tool:
                tool.write_gps(str(source / '參考照片.jpg'), 25.033964, 121.564468)
                before = tool.extract([str(source / '待補照片.jpg')])[0][0]
            MediaIndexer(store.path, exiftool_path=executable[0]).scan_root(root_id)
            target = next(p for p in store.media(root_id, '.') if p['relative_path'] == '待補照片.jpg')
            mtime = (source / '待補照片.jpg').stat().st_mtime_ns
            store.submit('smoke-write-0001', {'ids': [target['id']], 'latitude': 25.033964,
                                             'longitude': 121.564468, 'label': 'Synthetic fixture'})
            assert DurableWriter(store, executable=executable[0]).step()
            with ExifToolSession(executable) as tool:
                after = tool.extract([str(source / '待補照片.jpg')])[0][0]
            assert after['ImageDataHash'] == before['ImageDataHash']
            assert abs(after['GPSLatitude'] - 25.033964) < 1e-6
            assert abs(after['GPSLongitude'] - 121.564468) < 1e-6
            assert (source / '待補照片.jpg').stat().st_mtime_ns == mtime
            store.set_preferences(False)
            assert Store(base / 'data').preferences()['hide_non_gps'] is False
            store.set_preferences(True)
            app = Workbench(base / 'data', executable[0], start_worker=False)
            app.geocoder.credentials = EmptyCredentials()
            # Enable the Google UI without a credential or any API request.
            # The UI check enters coordinates, which never calls Geocoding.
            app.geocoder.configured = lambda: True
            app.geocoder._configured_hint = True  # /api/geocode/settings reads this hint, never Keychain.
            # Verify recovery from a failed first album request in the real WebView.
            original_media = app.store.media
            media_attempts = 0

            def transient_media(root_id, folder):
                nonlocal media_attempts
                media_attempts += 1
                if media_attempts == 1:
                    raise ValueError('Synthetic temporary album read failure')
                return original_media(root_id, folder)

            app.store.media = transient_media
            assert app.thumbnails.get(target['id']).content_type == 'image/jpeg'
            counts = store.summary()['gps_breakdown']
            assert counts['located'] == 2 and counts['screenshots'] == 1 and counts['not_needed'] == 1
            result['checks'] = ['google_https_trust', 'unicode_paths', 'gps_roundtrip', 'image_hash_preserved',
                                'mtime_preserved', 'preferences_restart', 'thumbnail', 'classification']
            server = Server(('127.0.0.1', 0), app)
            server.app.desktop = True
            address = f'http://127.0.0.1:{server.server_port}/'
            import webview
            window = webview.create_window('CPhotos GPS build verification', address, width=1000, height=720)
            completed = threading.Event()

            def finish(value):
                try:
                    # pywebview turns a rejected promise into {} because Error fields are not
                    # enumerable, so the page script catches its own failure and names the step.
                    assert isinstance(value, dict) and 'error' not in value and 'located' in value, \
                        f'WebView check failed: {value!r}'
                    assert value['located'] == '2' and value['missing'] == '0' and value['ignored'] == '2', value
                    assert __version__ in value['version'] and value['connection'] == '已連線', value
                    assert value['selected'] == 4 and value['manualCount'] == 3, value
                    assert value['mapVisible'] and 'q=25.033964%2C121.564468' in value['map'], value
                    assert value['sidebarUsage'] and value['usageThreshold'], value
                    assert value['retryWorked'] and media_attempts >= 2, value
                    result['checks'].extend(['native_webview_ui', 'unhidden_bulk_selection', 'search_map', 'sidebar_usage', 'gallery_retry'])
                    result['ok'] = True
                except Exception:
                    result['error'] = traceback.format_exc()
                finally:
                    completed.set()
                    window.destroy()

            def verify():
                try:
                    window.evaluate_js('''(async()=>{
                        let step='start';
                        const $=selector=>document.querySelector(selector);
                        async function until(label,ready){
                            step=label;
                            for(let n=0;n<150;n++){
                                if(ready())return;
                                await new Promise(resolve=>setTimeout(resolve,100));
                            }
                            throw Error('Timed out waiting for '+label);
                        }
                        try{
                            await until('overview counts',()=>$('#located')?.textContent==='2');
                            $('.side-nav a[href="#manual"]').click();
                            await until('manual page',()=>!$('#manual').hidden);
                            // The source root is always listed in the sidebar tree, even when finished folders are hidden.
                            const sourceRow='#folder-tree .tree-row[data-folder="."] [data-open]';
                            await until('source folder in sidebar tree',()=>$(sourceRow));
                            $(sourceRow).click();
                            await until('album retry button',()=>$('[data-reload-gallery]'));
                            const retry=$('[data-reload-gallery]');
                            const retryVisible=!state.folderLoading&&Boolean(state.folderError);
                            if(!retryVisible)throw Error('Album read failure did not offer retry');
                            retry.click();
                            await until('album reload',()=>state.items.length===4&&!state.folderLoading);
                            await until('show-screenshots button',()=>!$('#hide-non-gps').hidden&&!$('#hide-non-gps').disabled);
                            $('#hide-non-gps').click();
                            await until('screenshots shown',()=>!state.hideNonGps);
                            await until('select-all enabled',()=>!$('#select-all').disabled);
                            $('#select-all').click();
                            await until('search provider settings',()=>state.providerReady);
                            step='coordinate search';
                            $('#place-search').value='25.033964,121.564468';
                            $('#place-form').dispatchEvent(new Event('submit',{cancelable:true}));
                            // Usage loads in the background after startup; a slow machine may not have it yet.
                            await until('Google usage',()=>state.usage);
                            step='usage threshold';
                            const usage=state.usage;
                            renderGoogleUsage({...usage,used:usage.limit*.8});
                            const atLimit=$('#search-usage').dataset.warning==='false';
                            renderGoogleUsage({...usage,used:Math.floor(usage.limit*.8)+1});
                            const aboveLimit=$('#search-usage').dataset.warning==='true';
                            renderGoogleUsage(usage);
                            step='collect results';
                            const card=id=>$(id)?.textContent;
                            return {located:card('#located'),missing:card('#jpeg-missing'),ignored:card('#ignored-total'),
                                    version:card('#app-version'),connection:card('#connection'),
                                    selected:state.selected.size,manualCount:GalleryFilter.manualTargets(state.items,state.selected).length,
                                    sidebarUsage:Boolean($('#search-usage').closest('.sidebar')),
                                    retryWorked:retryVisible&&!state.folderError&&!state.folderLoading&&state.items.length===4,
                                    usageThreshold:atLimit&&aboveLimit,
                                    mapVisible:!$('#search-map-section').hidden,
                                    map:$('#search-map').src};
                        }catch(e){
                            const app=typeof state==='undefined'?{}:state;
                            return {error:String(e&&e.message||e),step,hash:location.hash,
                                    located:$('#located')?.textContent,tree:$('#folder-tree')?.children.length,
                                    folderLoading:app.folderLoading,folderError:app.folderError,items:app.items?.length,
                                    galleryWidth:$('#gallery')?.clientWidth,window:[innerWidth,innerHeight],
                                    visibility:document.visibilityState,page:app.page,provider:app.provider,
                                    usage:Boolean(app.usage),banner:$('#error')?.textContent};
                        }
                    })()''', callback=finish)
                except Exception:
                    result['error'] = traceback.format_exc()
                    completed.set()
                    window.destroy()

            window.events.loaded += verify
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                webview.start(gui='edgechromium' if platform.system() == 'Windows' else None, private_mode=True)
                assert completed.is_set() and result['ok'], result.get('error', 'Native window did not complete')
            finally:
                server.shutdown()
                app.close()
                server.server_close()
    except Exception:
        result['ok'] = False
        result['error'] = traceback.format_exc()
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['ok'] else 1
