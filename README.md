# Library Importer 0.1.5

İndirdiğin KiCad komponentlerini tek pencereden kullanıcı kütüphanelerine ekler.
Windows ve KiCad 10 için ilk herkese açık test sürümüdür. İndirdiğin dosyalarla çevrimdışı çalışır.

Kurulum için [Library Importer 0.1.5 sürümündeki PCM ZIP'ini](https://github.com/MEY-26/kicad-library-importer/releases/tag/v0.1.5)
indir. KiCad'de **Plugin and Content Manager → Dosyadan Kur** seçeneğinden ZIP'i aç.

## 0.1.5

- Bazı footprintlerde aynı çaplı iki delikten birini kapalı gösteren 3B PCB gövdesi sorunu giderildi. Önizleme gövdesi, gerçek delik konturlarından oluşturulur; bakır, maske, komponent ve kaynak footprint korunur.
- Fixed a closed PCB opening in two-hole footprints. The preview body uses actual drilled contours while preserving copper, mask, component geometry and source footprints.

## 0.1.4

- Canlı 3B önizlemede footprintin çevresinde 2 mm paylı, standart 1,6 mm kalınlığında PCB parçası gösterilir.
- Pad ve montaj delikleri, oval delikler dahil, gerçek KiCad geometrisiyle açılır. Model ayarları değişirken PCB ve delikler sabit kalır; yalnız geçici önizleme kartı kullanılır.
- Live 3D includes a standard nominal 1.6 mm PCB coupon with a 2 mm margin. Real pad/mounting holes, including slots, are cut by KiCad and stay fixed during model edits. Source libraries and the open PCB are preserved.

## 0.1.3

- KiCad içindeki 3B önizlemede geçici karta parça eklenmesini engelleyen BOARD/SWIG nesne hatası giderildi. Geometri, kurulu KiCad Python’u ile ayrı süreçte hazırlanır ve açık PCB değiştirilmez.
- Önizlemedeki footprint metinleri gizlenir; kullanım ipuçları modelden ayrı alt şeritte gösterilir. Kaynak footprint değişmez.
- Fixed the embedded KiCad BOARD/SWIG error by preparing geometry in a separate installed KiCad Python process without touching the open PCB.
- Footprint text is hidden only in the temporary preview; help appears below the model canvas.

## 0.1.2

- Önizleme ve durum metinleri seçili dili izler; dil değişiminde model, kamera, aktarım seçimleri ve hedef kütüphane korunur.
- KiCad koyu temadayken eklentinin kaydırma çubukları ve metin alanları açık kalır.
- Preview and status messages follow the selected language without resetting the model, camera, checked parts or target library.
- Native scrollbars and text fields stay light inside KiCad’s dark host; the host theme is preserved.

## Kullanım

1. PCB Editor → **Tools → External Plugins → Library Importer** menüsünden aç.
   Alternatif olarak `launch.ps1` ile bağımsız pencereyi açabilirsin;
   bu PowerShell başlatıcısı KiCad'in Python'unu kullanır.
2. **Dosya…** ile indirdiğin ZIP'i veya `.kicad_sym` / `.kicad_mod` dosyasını;
   **Klasör…** ile açılmış bir indirme klasörünü seç. **İncele** düğmesine bas.
3. Aktarılacak sembol ve footprintleri işaretle. Satırın adına tıklamak yalnız
   önizlemeyi değiştirir; yanındaki kutu içe aktarmayı açıp kapatır.
4. Otomatik kategoriyi, özel kütüphane adını veya mevcut kullanıcı kütüphaneni seç.
   İstersen hedef dosyaları ve kütüphane takma adlarını ayrı ayrı belirle.
5. **Canlı 3B** sekmesinden ofseti (mm), dönüşü (derece), ölçeği ve
   model dosyasını kontrol et. Birden fazla model varsa düzenlenecek modeli seç.
   Hazır gelen konumlar korunur; geometriden tahmini hizalama yapılmaz.
   Sekme açıldığında gerçek KiCad geometrisi otomatik yüklenir; ilk yükleme
   birkaç saniye sürebilir. Ayarların yanındaki görünümde sürükleyerek döndür,
   tekerlekle yakınlaştır. Değerleri değiştirdikçe model anında güncellenir;
   ayrıca önizleme düğmesine basılmaz. Footprint ve padler yerinde kalır.
6. **Planı göster** ile kopyalanacak dosyaları ve tam sembol/footprint kimliklerini
   incele. **Kütüphaneye ekle** ile uygula. Sonuçta yedek klasörünün yolu gösterilir.
7. Yeni parçayı göremiyorsan ilgili sembol/footprint seçiciyi veya editörü yeniden aç.
   KiCad açık kütüphane tablolarını önbellekte tutabilir.

## Kütüphaneler ve dosyalar

Örneğin bir diyot için `User_Diode`, anahtar için `User_Switch` önerilir.
KiCad ile gelen kurulum kütüphaneleri doğrudan değiştirilmez; bu seçimde aynı
kategoride kullanıcı kütüphanesi oluşturulur. Var olan özel kütüphanelerine
doğrudan birleştirme yapılabilir. Böylece KiCad güncellemeleri eklediğin parçayı
silmez. Varsayılan kök `Documents/KiCad/10.0/libraries/Imported` dizinidir.
Semboller `.kicad_sym`, footprintler `.pretty`, modeller `.3dshapes` dizinine gider.
Sembolün Footprint alanı ve footprintin model dosyası yolu birlikte güncellenir.
Yerel ayarlar ve dil tercihi `%APPDATA%/kicad/10.0/library_importer/settings.json`
dosyasında saklanır. Projeye özel veya genel kütüphane tablosu kaydı seçilebilir.

Kaynak varsayılan olarak yerinde kalır. İsteğe bağlı taşıma, başarılı aktarımdan
sonra asıl ZIP'i/klasörü `ImportedSources` arşivine taşır; silme yapmaz.
Başka diske atomik taşıma mümkün değilse kütüphane kurulmuş kalır, kaynak
yerinde bırakılır ve sonuçta bildirilir. Çakışmada yeni ad, atlama veya yedekleyip
değiştirme seçilir. Önizlemeden sonra değişen kaynak/hedef tekrar incelenmelidir.

Sembol, footprint, 3D dosyaları ve lisans bilgileri veri olarak okunur. İndirmedeki
betikler/kurucular çalıştırılmaz. Bozuk paketler, dizin dışına çıkan ZIP yolları
ve aşırı büyük arşivler reddedilir. Mevcut hedef dosyaların kopyaları ve işlem
kaydı `ImportBackups` içinde tutulur. Aktarımın bir adımı başarısız olursa o
işlemin dosya değişiklikleri geri alınır; dışarıdan yapılan değişiklikler ezilmez.
İndirilen komponentlerin kendi lisansları geçerlidir; eklentinin MIT lisansı
üçüncü taraf komponent dosyalarının lisansını değiştirmez.

## 3D önizleme

KiCad'in kurulu `kicad-cli` aracı geçici kütüphaneler ve bir önizleme kartından
GLB üretir. Eklenti modeli çevrimdışı WebGL ile gösterir; CDN, uzak sunucu veya
ek Python paketi kullanmaz. Önizleme için gerçek proje kartı açılmaz/değişmez.
Ofset, dönüş ve ölçek düzenlemeleri yüklenmiş geometriye uygulanır; bu sırada
STEP dosyası yeniden dönüştürülmez ve bakış açısı/yakınlaştırma korunur.
Model dosyasını veya footprinti değiştirince gerekli geometri hazırlanır;
iki son sahne bellekte tutulur. Aynı seçimlere geri dönmek önbelleği kullanır.
Birden fazla bağlı model ayrı ayrı düzenlenir. Kaynak dosyalar önizleme boyunca
değiştirilmez; düzenlemeler yalnız aktarılacak footprint kopyasına yazılır.
Gömülü Edge WebView2 kullanılamıyorsa hazırlanan geçici kart KiCad'de açılabilir;
3D Viewer için `Alt+3` kullanılır. Modelin doğru hizalandığını önizlemede kontrol et.
Otomatik mekanik hizalama ve uzaktan komponent arama sonraki sürümlere bırakıldı.

## Değişiklikler · 0.1.1

- Ayarların yanında otomatik yüklenen gömülü canlı 3B görünüm.
- Model başına ofset, dönüş ve ölçek değişikliklerinde yeniden dışa aktarmadan
  güncelleme; sabit footprint/padler ve korunan kamera.
- Kaynak/model değişiminde eski önizlemenin temizlenmesi; iki sahnelik önbellek.

## Geliştirme ve kurulum

KiCad 10'un `python.exe` çalışma zamanı yeterlidir; standart kütüphane,
KiCad'in `pcbnew` ve `wxPython` modülleri kullanılır. Ağdan bağımlılık indirilmez.

```powershell
& 'C:\Program Files\KiCad\10.0\bin\python.exe' -m unittest discover -s library_importer/tests -v
& 'C:\Program Files\KiCad\10.0\bin\python.exe' build_pcm.py
.\install.ps1
```

İçe aktarıcı kaynakları `library_importer/` altındadır. Testler sentetik
kütüphaneleri geçici dizinlerde kullanır. Komponent ZIP'i, gerçek projeler ve
geçici 3D dosyaları dağıtım paketine girmez. Yerel kurulumla PCM kurulumunu
aynı anda kullanma; iki menü girişi oluşabilir.

## English

Import downloaded ZIPs, folders, modern KiCad symbols/footprints and STEP/VRML
models into an existing custom library or a managed category library. Review
the import plan before applying. Symbol footprint IDs and model paths are
relinked together. Bundled KiCad libraries use a user-owned companion category.
Copy is the default; optional source archiving happens only after a successful
import. Conflicts can be renamed, skipped or backed up and replaced. Backups,
stale-file checks and rollback protect existing library/table contents.

The interface includes English and Turkish, symbol/footprint previews and an
embedded **Live 3D** tab showing native KiCad geometry beside the controls.
Opening the tab loads geometry automatically; the first load may take a few
seconds. Offset, rotation and scale update each model immediately without
re-exporting STEP geometry. Pads and footprint geometry remain fixed; camera
angle and zoom are preserved. Changing the model file or footprint prepares
the required geometry, with the two most recent scenes cached in memory.
Source transforms are preserved initially, and previewing never modifies the
downloaded files or the current PCB. Native 3D preview uses installed KiCad CLI
and Windows Edge WebView2. Reopen KiCad's
chooser/editor after registration if the new library is cached. No online
component search, automatic mechanical alignment or dependency downloader is
included in this testing release.

Version 0.1.1 adds the embedded live view, independent per-model transforms,
camera preservation and a two-scene cache.
