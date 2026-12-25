# Windows yakalama: ABI haritası ve kabul testi

`template/.claude/scripts/beyin_v3_yakala.py` içindeki Windows yakalama yolunun (WGC, PrintWindow, MSAA)
GUID, slot, sabit ve kaynak kaydı. Kullanıcı rehberi [YAKALA.md](YAKALA.md) dosyasıdır.

Değerler Microsoft'un Windows SDK header'larıyla karşılaştırıldı. Bağlantılardaki `main` hareketli
daldır, sabitlenmiş bir SDK sürümü değildir. Linux'ta geçen model testleri gerçek Windows'ta kare ya da
adres alındığını kanıtlamaz; bunun için [aşağıdaki](#gerçek-windows-doğrulaması) komutları çalıştırın.

## WGC ve D3D11 IID'leri

Koddaki karşılığı `WGC_IIDS`. Kaynak numaraları [Kaynaklar](#kaynaklar) bölümündedir.

| Arayüz | GUID | Kaynak |
|---|---|---|
| `IGraphicsCaptureItemInterop` | `3628e81b-3cac-4c60-b7f4-23ce0e0c3356` | S02 |
| `IGraphicsCaptureItem` | `79c3f95b-31f7-4ec2-a464-632ef5d30760` | S01 |
| `IGraphicsCaptureSessionStatics` | `2224a540-5974-49aa-b232-0882536f4cb5` | S01 |
| `IDirect3D11CaptureFramePoolStatics2` | `589b103f-6bbc-5df5-a991-02e28b3b66d5` | S01 |
| `IDirect3D11CaptureFramePool` | `24eb6d22-1975-422e-82e7-780dbd8ddf24` | S01 |
| `IGraphicsCaptureSession` | `814e42a9-f70f-4ad7-939b-fddcc6eb880d` | S01 |
| `IDirect3D11CaptureFrame` | `fa50c623-38da-4b32-acf3-fa9734ad800e` | S01 |
| `IDirect3DDxgiInterfaceAccess` | `a9b3d012-3df2-4ee3-b8d1-8695f457d3c1` | S03 |
| `IDirect3DDevice` | `a37624ab-8d5f-4650-9d3e-9eae3d9bc670` | S04 |
| `IDXGIDevice` | `54ec77fa-1377-44e6-8c32-88fd5f44c84c` | S06 |
| `ID3D11Device` | `db6f6ddb-ac77-4e88-8253-819df9bbf140` | S05 |
| `ID3D11DeviceContext` | `c0bfa96c-e089-44fb-8eaf-26f8796190da` | S05 |
| `ID3D11Texture2D` | `6f15aaf2-d208-4e89-9ab4-489535d34f9c` | S05 |
| `IClosable` | `30d5a829-7fa4-4026-83bb-d75bae4ea99e` | S07 |

`ID3D11Device` ve `ID3D11DeviceContext` adresleri `D3D11CreateDevice` çıkışından, frame, session ve pool
adresleri kendi WinRT metotlarının çıkışından gelir; bu IID'lerle ek QueryInterface yapılmaz.

## WGC ve D3D11 vtable slotları

Koddaki karşılığı `WGC_SLOTS`. Sayılar **0 tabanlıdır** ve miras alınan slotları içerir. IUnknown:
QueryInterface=0, AddRef=1, Release=2. IInspectable ayrıca GetIids=3, GetRuntimeClassName=4,
GetTrustLevel=5 içerir; bu yüzden ilk WinRT metodu genellikle 6'dır.

| Arayüz | Slot | Metot | Dönüş / kritik argüman | Kaynak |
|---|---:|---|---|---|
| Bütün arayüzler | 0 | QueryInterface | HRESULT; GUID*, void** | SDK |
| Bütün arayüzler | 2 | Release | ULONG (32 bit); HRESULT değil | SDK |
| IGraphicsCaptureItemInterop | 3 | CreateForWindow | HRESULT; HWND, REFIID, void** | S02 |
| IGraphicsCaptureSessionStatics | 6 | IsSupported | HRESULT; WinRT boolean* (8 bit) | S01 |
| IGraphicsCaptureItem | 7 | get_Size | HRESULT; SizeInt32* | S01 |
| IDirect3D11CaptureFramePoolStatics2 | 6 | CreateFreeThreaded | HRESULT; device*, pixel format, buffer count, SizeInt32 **değer**, pool** | S01 |
| IDirect3D11CaptureFramePool | 7 | TryGetNextFrame | HRESULT; frame** | S01 |
| IDirect3D11CaptureFramePool | 10 | CreateCaptureSession | HRESULT; item*, session** | S01 |
| IGraphicsCaptureSession | 6 | StartCapture | HRESULT | S01 |
| IDirect3D11CaptureFrame | 6 | get_Surface | HRESULT; surface** | S01 |
| IDirect3D11CaptureFrame | 8 | get_ContentSize | HRESULT; SizeInt32* | S01 |
| IDirect3DDxgiInterfaceAccess | 3 | GetInterface | HRESULT; REFIID, void** | S03 |
| ID3D11Device | 5 | CreateTexture2D | HRESULT; D3D11_TEXTURE2D_DESC*, initial-data*, texture** | S05 |
| ID3D11Texture2D | 10 | GetDesc | **void**; D3D11_TEXTURE2D_DESC* | S05 |
| ID3D11DeviceContext | 47 | CopyResource | **void**; destination*, source* | S05 |
| ID3D11DeviceContext | 14 | Map | HRESULT; resource*, subresource, map type, flags, mapped* | S05 |
| ID3D11DeviceContext | 15 | Unmap | **void**; resource*, subresource | S05 |
| IClosable | 6 | Close | HRESULT | S07 |

Slot tuzakları: `ID3D11Texture2D` IUnknown, ID3D11DeviceChild ve ID3D11Resource metotlarını,
`ID3D11DeviceContext` ID3D11DeviceChild metotlarını miras alır; numara, metodun header'da görünen sırası
değildir. FramePool sırası Recreate=6, TryGetNextFrame=7, add/remove_FrameArrived=8/9,
CreateCaptureSession=10'dur. 8/9 **çağrılmaz**: pool kısa aralıklı `TryGetNextFrame` ile okunur, bu
yüzden event delegate GUID'i ve DispatcherQueue gerekmez. [S01, S09]

## Export fonksiyonlar ve veri düzeni

`combase.dll`: RoInitialize(uint32)->HRESULT, RoUninitialize()->void,
WindowsCreateString(wchar*,uint32,HSTRING*)->HRESULT, WindowsDeleteString(HSTRING)->HRESULT,
RoGetActivationFactory(HSTRING,GUID*,void**)->HRESULT. [S23, S24]

`d3d11.dll`: D3D11CreateDevice ve CreateDirect3D11DeviceFromDXGIDevice. İkincisi IDXGIDevice* alıp
**IInspectable*** verir; IDirect3DDevice için QueryInterface bundan sonra yapılır. [S03, S22]

| Düzen | Boyut / sözleşme |
|---|---|
| GUID | 16 byte; ilk üç alan little-endian, kalan 8 byte olduğu gibi |
| HRESULT / ULONG | int32 / uint32; Linux `c_long` genişliği kullanılmaz |
| HWND / COM / HSTRING | pointer genişliği |
| SizeInt32 | 8 byte; iki int32 |
| D3D11_TEXTURE2D_DESC | 44 byte; DXGI_SAMPLE_DESC dahil |
| D3D11_MAPPED_SUBRESOURCE | x64'te 16, x86'da 12 byte; pointer + iki uint32 |

D3D ayarları: hardware driver=1, BGRA_SUPPORT=0x20, SDK_VERSION=7, DXGI_FORMAT_B8G8R8A8_UNORM=87, iki frame
buffer. Staging texture: Usage=3, BindFlags=0, CPUAccessFlags=0x20000, MiscFlags=0. Map type READ=1,
flags=0. Texture ve ContentSize ayrı denetlenir, gerçek `RowPitch` kullanılır. [S01, S05, S17]

## Yaşam döngüsü ve süre sınırları

WGC, PrintWindow, MSAA ve UI Automation okumaları sonlandırılabilir yardımcı süreçte çalışır, Tk ya da kısayol thread'inde değil.
`_WGCSession` içinde başarılı RoInitialize(1) (S_FALSE dahil) bir RoUninitialize ile dengelenir. Çıkış
pointer'ları çağrıdan **önce** scope'a kaydolur, böylece kısmi hatada da elde edilen referanslar ters
sırada bırakılır; bir Close hatası kalan Release çağrılarını atlatmaz. Map başarılıysa kopyalama hata verse
de Unmap çalışır. Süre dolunca süreç/job öldürülür; o durumda Python'un `finally` bloklarının çalıştığı
varsayılmaz, kaynakları süreç ölümü geri verir. [S16]

| Okuma | Süre | Koddaki ad |
|---|---:|---|
| WGC süreci / içindeki kare beklemesi | 2,5 sn / 1,5 sn | `WGC_TIMEOUT` / `_win_wgc_png` |
| PrintWindow (WGC başarısızsa ayrı süreç) [S15] | 1,2 sn | `PRINTWINDOW_TIMEOUT` |
| Firefox ve Zen belgesi, Chromium imleç bağlantısı | 1,0 sn | `ADDRESS_TIMEOUT` |
| Opera ve Yandex belgesi, Chromium sayfa adresi | 1,8 sn | `OPERA_TIMEOUT` |

Süreç başlatma ve sonlandırma giderleri eklenir; bunlar uçtan uca garanti değildir.

## Sınırlar

Tam ekran oyun, DRM/korumalı pencere, güvenli UAC masaüstü, UIPI/yetki farkı ve ekran kilidinde görüntü
garanti değildir. WGC yolu SDR BGRA8 üretir, HDR ton eşleme yoktur. Koruma aşılmaz, hata halinde ekran
BitBlt'a dönülmez. [S08, S21]

## MSAA: IAccessible

Opera/Yandex renderer'ı ve Firefox/Zen aynı arayüzle okunur.

- IAccessible IID: `618736e0-3c3d-11cf-810c-00aa00389b71` (IDispatch'i miras alır).
- IUnknown IID (ağaç döngüsü denetimi): `00000000-0000-0000-c000-000000000046`.
- `AccessibleObjectFromWindow(HWND, OBJID_CLIENT=0xfffffffc, IID_IAccessible, void**)`. [B06-B09]

| Slot | Metot | Kritik argüman / sonuç |
|---:|---|---|
| 0 | QueryInterface | GUID*, void** |
| 2 | Release | uint32, HRESULT değil |
| 7 | get_accParent | IDispatch**; IAccessible için ayrıca QueryInterface gerekir |
| 8 | get_accChildCount | int32* |
| 10 | get_accName | VARIANT child değer olarak, BSTR* |
| 11 | get_accValue | VARIANT child değer olarak, BSTR*; Document/Link tam URL |
| 13 | get_accRole | VARIANT child değer olarak, VARIANT*; VT_I4 |
| 14 | get_accState | VARIANT child değer olarak, VARIANT*; VT_I4 |
| 22 | accLocation | Dört int32* (x, y, genişlik, yükseklik), VARIANT child değer olarak |

Roller: APPLICATION=14, DOCUMENT=15, LINK=30. Durumlar: BUSY=0x800, INVISIBLE=0x8000, OFFSCREEN=0x10000.
CHILDID_SELF, `VARIANT VT_I4=0`'dır.

| Tür / export | Sözleşme |
|---|---|
| POINT | İki int32, 8 byte; fiziksel ekran koordinatı |
| VARIANT | Win32'de 16, Win64'te 24 byte, 8 byte hizalama: 8 byte başlık + 64 bit skaler ve iki pointer'lık (VT_RECORD) union. VT_I4 yalnız alt 32 bitten okunur |
| CoInitializeEx | MTA; S_OK ve S_FALSE bir CoUninitialize ile dengelenir |
| AccessibleObjectFromPoint | POINT değer olarak, IAccessible**, VARIANT* child |
| AccessibleChildren | IAccessible*, LONG başlangıç/adet, VARIANT*, LONG* gerçek adet |
| SysStringLen / SysFreeString | Firefox/Zen okumasında en çok 32768 UTF-16 birimi; her BSTR bırakılır |
| VariantClear | Dönen VARIANT'lar hata akışında da temizlenir |

## UI Automation

Chromium adres kutusu, bağlantı ve uyandırma okumaları `CUIAutomation`
(`ff48dba4-60ef-4201-aa87-54103eef594e`) nesnesini `IUIAutomation`
(`30cbe57d-d9d0-452a-ab13-7ac5ac4825ee`) ile açar. Threading: [S10]. Bu
bölüm koddan yazıldı; SDK header'ıyla ayrıca karşılaştırılmadı.

| Arayüz | Slot | Metot |
|---|---:|---|
| IUIAutomation | 6 / 23 | ElementFromHandle / CreatePropertyCondition |
| IUIAutomationElement | 5 / 6 / 10 | FindFirst / FindAll / GetCurrentPropertyValue |
| IUIAutomationElementArray | 3 / 4 | get_Length / GetElement |

## Opera ve Yandex: renderer belgesi

Üst pencerenin UIA ağacı sayfa bağlantılarını göstermeyebilir. `_opera_snapshot`, `EnumChildWindows` ile
görünür tek `Chrome_RenderWidgetHostHWND` penceresini bulur; `IsChild`, `GetAncestor(GA_ROOT)` ve PID
üst pencereyle eşleşmelidir. Belge rolü DOCUMENT, değeri açık bir HTTP(S) adresi olmalıdır.

- Web erişilebilirliği kapalıysa MSAA `Chrome Legacy Window` yer tutucusu döner ve MSAA onu açmaz.
  Renderer'a bir kez UI Automation isteği yapılır (`_uia_touch`, sonucu okunmaz) ve belge en çok 0,8
  saniye (`OPERA_WARMUP`) beklenir.
- Belge ve bağlantı ikişer kez okunur ve aynı olmalıdır; foreground ya da renderer değişirse sonuç yoktur.
- Belge ağacı başka sekmenin ya da iframe'in adresini bulmak için taranmaz.
- Yandex'in `browser.exe` adı genel olduğu için exe yolu `\YandexBrowser\Application\browser.exe` ile
  bitmelidir; standart dışı kurulumda adres alınmaz. [B10]

Diğer Chromium pencerelerinde (`_chromium_committed_url`) adres kutusundaki açık HTTP(S) değeri doğrudan
doğrulanır. Şema gizlenmişse aynı süreçte `_opera_snapshot` ile gerçek belge adresi alınır ve görünen metinle
karşılaştırılır; yalnız kök sondaki `/` ve gizlenen baştaki `www.` farkı kabul edilir. Odaklı ya da
okunamayan kutuda fallback yoktur. IDN ya da percent-encoding gösterimi farklıysa sonuç boş kalabilir.
Arc ve Samsung Windows okuyucuları yoktur.

## Firefox ve Zen: belge ve bağlantı

`_gecko_snapshot`, tam exe adını (`firefox`, `zen`), `MozillaWindowClass` sınıfını, PID'i ve exe yolunu
okumanın başında ve sonunda eşleştirir. Firefox'un kendi arayüzü APPLICATION, web içeriği DOCUMENT rolü
verir; `chrome://` için özel istisna yoktur. [B01-B05]

- **Pencere başlığı.** Son parça tam marka adı olmalıdır (`Sayfa - Mozilla Firefox`, profil adı araya
  girebilir). Gizli pencere, Tor Browser ve tanınmayan başlıkta hiçbir şey okunmaz. Sürekli gizli
  gezinti ayarı (`browser.privatebrowsing.autostart`) başlıkta görünmez: o pencere sıradan pencere gibi
  **okunur**.
- **Belge.** En çok 512 düğüm ve 32 seviye taranır, gizli alt ağaç atlanır, belgenin içine inilmez. Tek
  görünür belge yoksa (yan yana iki belge, BUSY, eksik değer, döngü, sınır aşımı) sonuç yoktur. İki
  okumada adres, başlık ve dikdörtgen aynı olmalı, ilk düğüm de hala aynı belgeyi göstermelidir.
  IUnknown eşitliği aranmaz: Firefox 162 aynı belge için her gezintide yeni COM nesnesi verir.
- **İmleç bağlantısı.** `AccessibleObjectFromPoint`'ten başlayıp en çok 64 üst nesnede LINK ve seçilen
  belge aranır; nokta bağlantının dikdörtgeninde ve kaynak pencerede olmalıdır. İki okuma eşleşmelidir.
  Araç çubuğu bağlantısı, iç içe iki bağlantı ve yüklenen iframe reddedilir. Kısayolda kaydedilen fiziksel
  nokta kullanılır. X/Instagram için ARIA gönderi fallback'i yoktur.
- **Ayırt edilemeyen durum.** Adresi, başlığı ve konumu aynı olan ikinci bir belge (iki okuma arasında
  yeniden yüklenmiş sayfa ya da kendini tam boy iframe'de gösteren sayfa) ayrı sayılmaz.

## Gerçek Windows doğrulaması

Tam depoda, repo kökünden çalıştırın. WGC testi kilidi açık bir masaüstü ister:

```powershell
py -3 -m unittest discover -s tests -p "v3_yakala*_test.py"
$env:BEYIN_TEST_WGC = "1"
py -3 -m unittest discover -s tests -p "v3_yakala_wgc_test.py" -v
Remove-Item Env:BEYIN_TEST_WGC
```

WGC testi yalnız kendi çizdiği pencereye erişir. Atlandıysa, foreground reddedildiyse ya da kare
gelmediyse geçmiş saymayın.

**Görüntü.** Geri sayımda hedef pencereye geçin:

```powershell
py -3 tests/manual_windows_capture.py --backend wgc --delay 5 --output .\wgc-game.png
py -3 tests/manual_windows_capture.py --backend printwindow --delay 5 --output .\printwindow-game.png
py -3 tests/manual_windows_capture.py --backend auto --delay 5 --output .\auto-game.png
py -3 tests/manual_windows_capture.py --url --delay 5
```

`--backend wgc` fallback yapmaz; `auto` WGC başarısızsa PrintWindow dener ve yaptığı denemeleri
`attempts` altında yazar. Başarıda çıkış kodu 0, görüntü ya da adres yoksa 2'dir. PNG'yi açıp doğru
pencereyi ve güncel kareyi kontrol edin: siyah görüntü de geçerli PNG olabilir. Araç kasaya yazmaz.
`--url` adresi konsola yazar; özel ya da token'lı adreslerin çıktısını paylaşmayın.

**Tarayıcı adresi ve bağlantısı:**

```powershell
py -3 tests/manual_browser_capture.py --delay 5 --repeat 20 --interval 1
py -3 tests/manual_browser_capture.py --delay 5 --expected-page https://example.com/
py -3 tests/manual_browser_capture.py --delay 5 --expect-empty
```

Bağlantının tam adresini biliyorsanız `--expected-hover` ekleyin. Beklenen değer vermezseniz çıkış 0
yalnız ölçümün bittiğini gösterir; `checked_samples` ve `mismatches` alanlarına bakın. Uyuşmazlık ya da okuma hatası varsa çıkış 1'dir. Adresler
yalnız `--show-urls` ile yazılır. p50/p95 için en az 20 örnek alın; `--repeat` en çok 20 olabilir.

**Kurulu kasada** `py -3 .\beyin.py yakala kur` ve `py -3 .\beyin.py yakala durum` çalıştırıp şunları deneyin:

- Chrome sayfası; adres çubuğuna yazılmış ama Enter'a basılmamış adres (kaydedilmemeli); Opera Air; Notepad.
- Oyunda pencere, kenarlıksız ve exclusive-fullscreen; ikinci monitör ve negatif koordinat; %100/%150/%200 DPI;
  yükseltilmiş uygulama; Alt+Tab.
- Firefox ve Zen: tek panel, yan yana görünüm, aynı adresli iki sekme, iframe içindeki bağlantı, gizli pencere.
- Yandex standart kurulum; Chromium ve Opera'da tarayıcı açıldıktan hemen sonraki ilk yakalama.
- 10 ardışık kısayol: tek pencere kalmalı, tekrar basmak eski notu koruyup pencereyi öne getirmeli, Esc
  kayıt yapmadan kapatmalı.

Belirsizlikte beklenen sonuç adresin boş kalmasıdır; yanlış adres hatadır. Firefox, Zen ve Yandex yolları
ile gizli pencere kuralı gerçek Windows'ta ölçülmedi. Sonuca Windows sürümünü, Python mimarisini,
tarayıcı sürümünü ve DPI'ı ekleyin.

## Kaynaklar

WGC ve genel Windows (erişim 13.10.2026):

- **S01** - [WGC WinRT ABI (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/winrt/windows.graphics.capture.h)
- **S02** - [IGraphicsCaptureItemInterop (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/um/Windows.Graphics.Capture.Interop.h)
- **S03** - [DXGI/WinRT interop (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/um/windows.graphics.directx.direct3d11.interop.h)
- **S04** - [Direct3D11 WinRT interfaces (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/winrt/windows.graphics.directx.direct3d11.h)
- **S05** - [D3D11 interfaces and structures (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/um/d3d11.h)
- **S06** - [DXGI interfaces (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/shared/dxgi.h)
- **S07** - [IClosable (Windows SDK)](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/winrt/windows.foundation.h)
- **S08** - [CreateForWindow; Windows 10 1903 / build 18362](https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createforwindow)
- **S09** - [CreateFreeThreaded](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.direct3d11captureframepool.createfreethreaded?view=winrt-26100)
- **S10** - [UI Automation threading](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)
- **S11** - [AllowSetForegroundWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-allowsetforegroundwindow)
- **S12** - [SetForegroundWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setforegroundwindow)
- **S13** - [LowLevelKeyboardProc](https://learn.microsoft.com/en-us/windows/win32/winmsg/lowlevelkeyboardproc)
- **S14** - [SetWinEventHook](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwineventhook)
- **S15** - [PrintWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow)
- **S16** - [Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
- **S17** - [D3D11_MAPPED_SUBRESOURCE; RowPitch](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/ns-d3d11-d3d11_mapped_subresource)
- **S18** - [CoInitializeEx](https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coinitializeex)
- **S19** - [GetClipboardSequenceNumber](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getclipboardsequencenumber)
- **S20** - [Delayed clipboard rendering](https://devblogs.microsoft.com/oldnewthing/20220609-00/?p=106731)
- **S21** - [Screen capture / HDR](https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture)
- **S22** - [D3D11CreateDevice](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/nf-d3d11-d3d11createdevice)
- **S23** - [RoInitialize](https://learn.microsoft.com/en-us/windows/win32/api/roapi/nf-roapi-roinitialize)
- **S24** - [RoGetActivationFactory](https://learn.microsoft.com/en-us/windows/win32/api/roapi/nf-roapi-rogetactivationfactory)
- **S25** - [Microsoft windows-rs generated WGC projection](https://raw.githubusercontent.com/microsoft/windows-rs/master/crates/libs/windows/src/Windows/Graphics/Capture/mod.rs)

Tarayıcı okuma (erişim 19.10.2026; hareketli `main` bağlantılarında incelenen dosyanın blob'u yazılıdır):

- **B01**: [Mozilla mimarisi](https://firefox-source-docs.mozilla.org/accessible/Architecture.html)
- **B02**: [MsaaAccessible.cpp](https://github.com/mozilla-firefox/firefox/blob/main/accessible/windows/msaa/MsaaAccessible.cpp), blob `3582dc88db83151e0a0a495c8f6c30fabcce1190`; Document accValue
- **B03**: [DocAccessible.cpp](https://github.com/mozilla-firefox/firefox/blob/main/accessible/generic/DocAccessible.cpp), blob `dea5590be46e864477913934d3968b5f38f5b4ee`; chrome/content rol farkı
- **B04**: [RoleMap.inc](https://github.com/mozilla-firefox/firefox/blob/main/accessible/base/RoleMap.inc), blob `2a56fff3f79f364af871139854420aee3106096f`; APPLICATION/DOCUMENT eşlemesi
- **B05**: [HTMLLinkAccessible.cpp](https://github.com/mozilla-firefox/firefox/blob/main/accessible/html/HTMLLinkAccessible.cpp), blob `7f50d03d7712ca28d719a7f3f027fda6674abd8f`; LINK ve GetLinkLocation
- **B06**: [Windows SDK oleacc.h](https://github.com/microsoft/win32metadata/blob/main/generation/WinSDK/RecompiledIdlHeaders/um/oleacc.h) ([ham dosya](https://raw.githubusercontent.com/microsoft/win32metadata/main/generation/WinSDK/RecompiledIdlHeaders/um/oleacc.h)), blob `179b03fa7f84399055a7e6638b9d2d67c7ac75e6`
- **B07**: [AccessibleChildren](https://learn.microsoft.com/en-us/windows/win32/api/oleacc/nf-oleacc-accessiblechildren), [AccessibleObjectFromPoint](https://learn.microsoft.com/en-us/windows/win32/api/oleacc/nf-oleacc-accessibleobjectfrompoint)
- **B08**: [get_accParent](https://learn.microsoft.com/en-us/windows/win32/api/oleacc/nf-oleacc-iaccessible-get_accparent), [accLocation](https://learn.microsoft.com/en-us/windows/win32/api/oleacc/nf-oleacc-iaccessible-acclocation)
- **B09**: [IUnknown QueryInterface](https://learn.microsoft.com/en-us/windows/win32/api/unknwn/nf-unknwn-iunknown-queryinterface(refiid_void)), [WindowFromPhysicalPoint](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-windowfromphysicalpoint)
- **B10**: [Yandex exe adı](https://browser.yandex.com/help/en/troubleshooting/troubleshooting?lang=en) ve [ürün yolu](https://browser.yandex.com.tr/help/en/troubleshooting/media)
