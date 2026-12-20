# TEFAS Sheets Bridge & Portföy Yönetim Sistemi (PYS) — `v7.1.3`

[![Version](https://img.shields.io/badge/version-v7.1.3-blue)](https://github.com/haktanerenkocan-ai/tefas-sheets-bridge/releases)
[![Data Source: pytefas](https://img.shields.io/badge/data%20source-pytefas-009688?logo=python&logoColor=white)](https://github.com/mirzazad/pytefas)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-orange)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Google%20Sheets%20%7C%20Flask%20%7C%20Gunicorn-lightgrey)](#sistem-mimarisi)

**TEFAS Sheets Bridge**, Türkiye Elektronik Fon Alım Satım Platformu (TEFAS) fon verilerini açık kaynaklı **[pytefas](https://github.com/mirzazad/pytefas)** kütüphanesi ve **Python (Flask / Gunicorn)** tabanlı hafif bir ara katman API üzerinden **Google E-Tablolar (Google Sheets)** çalışma kitabına aktaran; çift katmanlı önbellek, 20 saniyelik yürütme bütçesi, FIFO maliyet motoru ve otomatik arşivleme özelliklerine sahip açık kaynaklı portföy yönetim sistemidir.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/haktanerenkocan-ai/tefas-sheets-bridge)

---

## İçindekiler

1. [Sistem Mimarisi](#sistem-mimarisi)
2. [Depo Yapısı](#depo-yapısı)
3. [Hızlı Başlangıç (5 Dakikada Hazır Şablon ile Kurulum)](#hızlı-başlangıç-5-dakikada-hazır-şablon-ile-kurulum)
4. [Farklı Ortamlarda Çalıştırma Seçenekleri](#farklı-ortamlarda-çalıştırma-seçenekleri)
5. [Ortam Değişkenleri (Environment Variables)](#ortam-değişkenleri-environment-variables)
6. [Web Kontrol Paneli ve Canlı Teşhis](#web-kontrol-paneli-ve-canlı-teşhis)
7. [Google E-Tablo Yapılandırması ve Zamanlayıcılar](#google-e-tablo-yapılandırması-ve-zamanlayıcılar)
8. [Özel E-Tablo Formülleri ve Menü Araçları](#özel-e-tablo-formülleri-ve-menü-araçları)
9. [API Uç Noktaları ve Örnek Yanıtlar](#api-uç-noktaları-ve-örnek-yanıtlar)
10. [Stopaj, Vergi ve İstisnai Fon Tasfiyesi Rehberi](#stopaj-vergi-ve-istisnai-fon-tasfiyesi-rehberi)
11. [Periyodik Tablo Bakım Takvimi](#periyodik-tablo-bakım-takvimi)
12. [Sorun Giderme ve Sıkça Sorulan Sorular (SSS)](#sorun-giderme-ve-sıkça-sorulan-sorular-sss)
13. [Teşekkürler, Güvenlik ve Lisans](#teşekkürler-güvenlik-ve-lisans)

---

## Sistem Mimarisi

```text
┌───────────────────────────┐      HTTPS (X-Api-Key)      ┌──────────────────────────────┐
│   Google E-Tablolar       │ ──────────────────────────► │   Python API (Flask/Gunicorn)│
│  (ANA_SAYFA, DATA, ARSIV) │                             │  • Bellek İçi Önbellek (TTL) │
└─────────────┬─────────────┘                             │  • Rate Limit & Token Koruma │
              │                                           │  • Web Kontrol & Test Paneli │
              ▼                                           └──────────────┬───────────────┘
┌───────────────────────────┐                                            │
│   Google Apps Script      │                                            ▼
│  • 15 dk Taze Cache       │                             ┌──────────────────────────────┐
│  • 6 sa Fon Bazlı Kalkan  │                             │       pytefas Crawler        │
│  • 20 sn Süre Bütçesi     │                             │    (Resmi TEFAS Veri Akışı)  │
│  • FIFO & Arşiv Motoru    │                             └──────────────────────────────┘
└───────────────────────────┘
```

### Temel Tasarım Prensipleri
- **Çift Katmanlı Dayanıklılık (Kalkan Cache):** Sunucu tarafında bellek içi önbellek, Google Apps Script tarafında ise **15 dakikalık taze önbellek** ve **6 saatlik (`21.600 sn`) fon bazlı yedek önbellek** bulunur. Yedekten kurtarılan eski fiyatlar asla taze önbelleğe yazılmaz ve `VERI_ZAMANI` / `VERI_YASI` formüllerinde `(Yedek)` etiketiyle açıkça belirtilir.
- **Soğuk Başlangıç ve 30 Saniye Limit Bütçesi:** İlk ağ denemesi Render ücretsiz katman uyanış süresi için `12 sn`, sonraki denemeler `4.5 sn` ile sınırlandırılmıştır; toplam yürütme `20 sn` bütçesini aşmadan yedek önbelleğe düşer.
- **Esnek Aralık Desteği (`2B / Yatay / Dikey`):** Fon kodları ister `B1:E1` gibi yatay, ister `A2:A10` gibi dikey aralıkta tutulsun; hücre düzenini bozmadan toplu sonuç döndürür.
- **Tek Tip Saat Dilimi (`GMT+3`):** Tarih/saat biçimlendirme, günlük/aylık kayıt ve otomatik tetikleyici uyku saatleri (`02:00–08:00`) merkezi `CONFIG.TIMEZONE` ayarı üzerinden yürütülür.

---

## Depo Yapısı

```text
tefas-sheets-bridge/
├── .github/workflows/ci.yml      # Otomatik pytest CI iş akışı
├── .python-version               # Render için Python sürümü (3.11.11)
├── .gitignore
├── app.py                        # Ana Flask API sunucusu, pytefas köprüsü ve web paneli
├── apps_script.js                # Google E-Tablolar özel formülleri, FIFO ve arşiv motoru
├── opsiyonel_drive_yedek.gs      # İsteğe bağlı haftalık Google Drive yedekleme modülü
├── render.yaml                   # Render dağıtım ayarları
├── requirements.txt              # Üretim Python bağımlılıkları (tam sürüm sabit)
├── requirements-dev.txt          # Geliştirme ve test bağımlılıkları (pytest)
├── tests/test_app.py             # API birim, cooldown ve hız sınırı (rate-limit) testleri
├── LICENSE                       # GNU Affero General Public License v3.0 (AGPL-3.0)
├── SECURITY.md                   # Güvenlik açığı bildirme yönergesi
└── README.md                     # Kurulum, kullanım ve teknik dokümantasyon
```

---

## Hızlı Başlangıç (5 Dakikada Hazır Şablon ile Kurulum)

1. **API Sunucusunu Başlatın:** Sayfanın üstündeki **Deploy to Render** butonunu kullanın veya depoyu GitHub hesabınıza **Fork** edip [Render](https://render.com/) üzerinde ücretsiz bir **Web Service** açarak dağıtın *(detaylar aşağıda [Seçenek A](#seçenek-a-render-önerilen-ücretsiz-bulut) adımında)*.
2. **Hazır E-Tablo Şablonunu Kopyalayın:**
   👉 **[Google E-Tablo Şablonunu Kopyala (Make a Copy)](https://docs.google.com/spreadsheets/d/1C_ncQ3jX0vyX1AjQeAC0JTJuCT4a6Xe8QDagC3TXJLg/copy)**
3. **API Bilgilerini Bağlayın:** Kopyaladığınız tabloda **Uzantılar > Apps Script** menüsünü açın, en üstteki `CONFIG` bölümüne kendi sunucu adresinizi yazıp kaydedin:
   ```javascript
   var CONFIG = {
     API_URL: "[https://SIZIN-SERVIS-ADINIZ.onrender.com](https://SIZIN-SERVIS-ADINIZ.onrender.com)",
     API_KEY: "", // Önerilen: Script Properties ("API_KEY") kullanın
     ...
   };
   ```
   Ardından **Proje Ayarları > Komut Dosyası Özellikleri (Script Properties)** bölümüne `API_KEY` adıyla Render'daki `ADMIN_TOKEN` değerinizi ekleyin *(boş bırakılırsa yedek olarak `CONFIG.API_KEY` okunur)*.
4. **Sayfayı Yenileyin:** E-Tablo sekmesini yenilediğinizde üst menüde **📊 Portföy Yöneticisi** menüsü görünecek ve örnek fonların fiyatları otomatik çekilecektir.

---

## Farklı Ortamlarda Çalıştırma Seçenekleri

### Seçenek A: Render (Önerilen Ücretsiz Bulut)
1. Sayfanın üstündeki **Deploy to Render** butonuna tıklayın veya repoyu kendi GitHub hesabınıza **Fork** edip Render panelinden **New + > Web Service** seçerek bağlayın:
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT app:app`
   > **Not:** Önbellek ve istek sınırı sayaçları bellek içinde tutulduğundan `--workers 1` kullanın. Birden fazla worker her biri için ayrı önbellek ve ayrı sayaç demektir. Depodaki `render.yaml` bu ayarlarla hazırdır.
2. **Environment Variables** sekmesine `ADMIN_TOKEN` değişkenini ekleyin ve güçlü bir parola tanımlayın.
3. Dağıtım tamamlandığında verilen `https://....onrender.com` adresini Google Sheets Apps Script içindeki `CONFIG.API_URL` alanına yapıştırın.

### Seçenek B: Yerel Bilgisayar (Windows / Linux / macOS)
```bash
git clone [https://github.com/haktanerenkocan-ai/tefas-sheets-bridge.git](https://github.com/haktanerenkocan-ai/tefas-sheets-bridge.git)
cd tefas-sheets-bridge

python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt

export ADMIN_TOKEN="yerel_gizli_anahtar"
export PORT=5000
python app.py
```
> **Not:** Google Apps Script `localhost` adreslerine erişemez. Yerel sunucuyu Google Sheets'e bağlamak için `cloudflared tunnel --url http://localhost:5000` veya `ngrok http 5000` ile HTTPS tüneli açabilirsiniz.

### Seçenek C: Docker ile Çalıştırma
```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "gunicorn --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:${PORT} app:app"]
```
```bash
docker build -t tefas-sheets-bridge .
docker run -d --name tefas-bridge --restart unless-stopped -p 8000:8000 -e ADMIN_TOKEN="guclu_gizli_anahtar" tefas-sheets-bridge
```

### Seçenek D: VPS (Ubuntu/Debian + systemd) veya Railway / Fly.io
- **Railway / Fly.io / Koyeb:** GitHub reponuzu bağlayın, başlatma komutu olarak `gunicorn --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT app:app` girin ve `ADMIN_TOKEN` ortam değişkenini tanımlayın.
- **Linux VPS (`systemd`):** Gunicorn servisini `127.0.0.1:8000` üzerinde başlatıp Nginx veya Caddy ile SSL (HTTPS) ters vekili tanımlayın.

---

## Ortam Değişkenleri (Environment Variables)

| Değişken | Zorunluluk | Varsayılan | Açıklama |
| :--- | :--- | :--- | :--- |
| `ADMIN_TOKEN` | **Güçlü şekilde önerilir** | `""` (Boş) | API uç noktalarını ve web kontrol panelini koruyan gizli anahtar. Boş bırakılırsa uç noktalar herkese açık olur; üretim ortamında mutlaka tanımlanmalıdır. |
| `PORT` | İsteğe Bağlı | `5000` | Uygulamanın dinleyeceği HTTP port numarası (Render bunu otomatik atar). |
| `CACHE_TTL_SEC` | İsteğe Bağlı | `900` | Sunucu tarafı bellek önbelleğinin saniye cinsinden geçerlilik süresi (`900` sn = 15 dakika). |
| `MAX_FUNDS_PER_REQUEST` | İsteğe Bağlı | `50` | Tek bir toplu istekte sorgulanabilecek maksimum fon kodu sayısı. |
| `RATE_LIMIT_PER_MIN` | İsteğe Bağlı | `60` | Doğru anahtarla gelen istekler için IP başına dakikalık istek sınırı. |
| `UNAUTH_RATE_LIMIT_PER_MIN` | İsteğe Bağlı | `20` | Anahtarsız veya yanlış anahtarlı istekler için IP başına dakikalık istek sınırı. |
| `FETCH_LOCK_WAIT_SEC` | İsteğe Bağlı | `10` | Aynı anda yalnızca tek TEFAS çekimi yapılır. Başka bir çekim sürerken gelen istek en fazla bu kadar saniye bekler, sonra `503` ve `Retry-After` döner. |
| `TEFAS_RATE_LIMIT_COOLDOWN_SEC` | İsteğe Bağlı | `60` | TEFAS hız sınırına takılınca sunucunun TEFAS'a yeni istek göndermeden beklediği süre (saniye). |
| `FORCE_COOLDOWN_SEC` | İsteğe Bağlı | `45` | Önbelleği atlayan canlı veri yenileme istekleri (`force=1`) için bekleme süresi (saniye). |
| `LOOKBACK_DAYS` | İsteğe Bağlı | `15` | TEFAS'tan geriye dönük kaç günlük veri çekileceği (uzun tatillerde boş veri riskini azaltır). |
| `DEFAULT_FUNDS` | İsteğe Bağlı | `AFT,GUH,KZL,GTL,AK3` | Web panelindeki varsayılan fon listesi. |
| `APP_TITLE` / `APP_SUBTITLE` | İsteğe Bağlı | Proje adı / alt başlık | Web kontrol panelinde görünen başlık ve alt başlık. |

---

## Web Kontrol Paneli ve Canlı Teşhis

Sunucu kök adresine (`https://SIZIN-SERVIS-ADINIZ.onrender.com/`) tarayıcıdan girdiğinizde yerleşik **Web Kontrol Paneli** açılır:
- **Sistem Telemetrisi:** Sunucunun anlık bellek (RAM) tüketimini, kesintisiz çalışma süresini (uptime) ve bellek içi önbellekteki kayıt sayısını gösterir.
- **Canlı Log Akışı:** Son API isteklerini, önbellek isabetlerini ve TEFAS bağlantı durumunu izlemenizi sağlar.
- **Canlı Fon Test Laboratuvarı:** `ADMIN_TOKEN` anahtarınızı girerek herhangi bir fon kodunu (`GTL`, `KZL`, `AFT` vb.) doğrudan tarayıcıdan test edebilirsiniz.

---

## Google E-Tablo Yapılandırması ve Zamanlayıcılar

### `DATA` Sekmesi Sütun Düzeni ve Veri Doğrulama
| Sütun | Başlık | Açıklama |
| :--- | :--- | :--- |
| `A` | `TARİH` | İşlem tarihi (`GG.AA.YYYY`; 2 haneli yıl girişleri de desteklenir, ör. `18.12.26` → `2026`, `70` altı `20xx` / `70–99` arası `19xx`) |
| `B` | `FON KODU` | 3 harfli TEFAS fon kodu (`GTL`, `KZL`, `AFT` vb.) |
| `C` | `İŞLEM TÜRÜ` | İzin verilen değerler: `Alış` (`Alım`), `Satış` (`Satım`), `Temettü`, `Kupon`, `Bedelsiz`, `Tasfiye` *(üst menüdeki `dataDogrulamaKur` aracı ile otomatik doğrulama kuralları ve açılır liste tanımlanabilir)* |
| `D` | `ADET` | Pay / lot miktarı |
| `E` | `BİRİM FİYAT` | İşlem birim fiyatı |
| `F` | `TUTAR` | Net işlem tutarı (arşivlenen satırlar `BITEN_ISLEMLER` sekmesine **değer olarak** sabitlenir; `DATA` içinde kalan aktif satırların formülleri korunur) |
| `G` | `KATEGORİ` | `onEdit` ile otomatik doldurulan fon kategorisi |
| `H` | `STOPAJ` | Satış anında kesilen stopaj vergisi (bilgi/raporlama amaçlı) |
| `I` | `MANUEL` | İstisnai tasfiye nakit ödemeleri (`C` boş bırakılıp `MANUEL > 0` girilirse fon `ANA_SAYFA` üst satırından kaldırıldığında arşivlenir; `Satış` satırlarında da kullanılabilir) |

### İsteğe Bağlı Google Drive Yedekleme İzni
Temel `apps_script.js` dosyası gizlilik gereği yalnızca aktif E-Tablo ve harici API erişimi izinlerini ister; tam Google Drive izni talep etmez. Haftalık otomatik yedekleme kullanmak isterseniz Apps Script projenize depodaki **`opsiyonel_drive_yedek.gs`** dosyasını ekleyip `otomatikYedekAlVeTemizle` fonksiyonu için haftalık tetikleyici kurabilirsiniz. Modül; ana betikle uyumlu çalışarak klasör adı (`BACKUP_FOLDER_NAME`), saklama süresi (`BACKUP_RETENTION_DAYS`), saat dilimi (`TIMEZONE`) ve bildirim başlığını (`MENU_NAME`) doğrudan ana `CONFIG` nesnesinden okur *(tanımlı değilse varsayılan değerlere düşer)*. `LockService` ile çakışma çözümü, `isTrashed` koruması, güvenli temizleme öneki (`" - Yedek ("`), yedek saklama (retention) mantığı ve gelişmiş hata/log yönetimi içerir.

### Önerilen Zamanlayıcılar (Apps Script Triggers)
| Fonksiyon | Tetikleyici Türü | Önerilen Sıklık | Görevi |
| :--- | :--- | :--- | :--- |
| `apiUyandir` | Zamana dayalı | Her 10 veya 15 dakikada bir | Render ücretsiz katman servisinin uyku moduna geçmesini önler (`02:00–08:00` `GMT+3` uyku saatlerinde pas geçilir). |
| `otomatikYenile` | Zamana dayalı | Saatlik | `ANA_SAYFA!Y1` hücresini güncelleyerek canlı fiyatları yeniler (`02:00–08:00` `GMT+3` uyku saatlerinde pas geçilir). |
| `gunlukKayit` | Zamana dayalı | Günlük (`18:00 - 19:00`) | Gün sonu brüt/net varlık ve USD karşılığını `ARSIV` sekmesine kaydeder. |
| `otomatikYedekAlVeTemizle` | Zamana dayalı | Haftalık *(Opsiyonel)* | `opsiyonel_drive_yedek.gs` eklendiyse `PYS Yedek Arşivi` klasörüne yedek alır. |

---

## Özel E-Tablo Formülleri ve Menü Araçları

### Özel Hücre Formülleri
| Formül | Açıklama ve Örnek |
| :--- | :--- |
| `=FON_TOPLU_CEK(aralik; tip; yenile)` | Belirtilen aralıktaki tüm fonların son birim fiyatını (`"fiyat"`) veya günlük yüzde değişimini (`"degisim"`) tek HTTP isteğiyle çeker.<br>**Örnek:** `=FON_TOPLU_CEK(B1:E1; "fiyat"; $Y$1)` |
| `=VERI_ZAMANI(aralik; yenile)` | Aralıktaki **en eski** fon verisinin çekilme zamanını (`CONFIG.TIMEZONE` / `GMT+3`, `gg.aa.yyyy ss:dd`) döndürür; yedek önbellekten gelen veri varsa `(Yedek)` etiketi ekler.<br>**Örnek:** `=VERI_ZAMANI(B1:E1; $Y$1)` |
| `=VERI_YASI(aralik; yenile)` | En eski verinin ne kadar süre önce güncellendiğini gösterir (`12 dk önce` veya `3 sa 10 dk önce (Yedek)`).<br>**Örnek:** `=VERI_YASI(B1:E1; $Y$1)` |
| `=FIFO_MALIYET(kod; data; biten)` | FIFO kuralına göre elde kalan lotların ağırlıklı ortalama maliyetini hesaplar (2 haneli yıl tarihlerini de destekler). Nakit temettü davranışını `CONFIG.TEMETTU_MALIYET_DUSUR` (`true`/`false`) ile değiştirebilirsiniz. |

### Üst Menü Araçları (`📊 Portföy Yöneticisi`)
- **🔄 Fiyatları Yenile (Canlı):** Önbelleği atlayarak (`force=1`) TEFAS'tan anlık veri çekimini tetikler (`FORCE_COOLDOWN_SEC`, varsayılan 45 sn bekleme süresine tabidir).
- **⚡ Sunucuyu Uyandır:** Sunucu bağlantısını elle test eder.
- **DATA Veri Doğrulama (`dataDogrulamaKur`):** `DATA` sayfası için otomatik veri doğrulama kurallarını (işlem türü açılır listesi vb.) kurar.
- **🧹 Bitenleri Arşivle:** Kapanmış pozisyonları kısmi tasfiyelerin erken kapatılmasını önleyerek `BITEN_ISLEMLER` sekmesine kırık satır referansı oluşmaması için **tutarlı değer olarak** yazar, yazımı doğrular ve yalnızca taşınan satırları alttan üste silerek `DATA` içindeki aktif satırların formüllerini korur. Tanınmayan işlem türü veya türü boş bırakılmış ancak adet/tutar girilmiş (`MANUEL` boş) bir satır varsa güvenlik için işlemi durdurur.
- **📈 Günlük Kayıt Al & 📆 Aylık Performans Mühürle:** Güçlendirilmiş doğrulama ve loglama desteğiyle günlük ve aylık kayıtları `GMT+3` saat diliminde, mükerrer satır oluşturmadan `ARSIV` sekmesine işler.

---

## API Uç Noktaları ve Örnek Yanıtlar

Kimlik doğrulama aktifken (`ADMIN_TOKEN` doluysa) veri ve yönetim uç noktalarına yalnızca **`X-Api-Key: <TOKEN>`** HTTP başlığı gönderilmelidir *(URL üzerinden `?token=` parametresi güvenlik nedeniyle desteklenmez)*.

| Uç Nokta | Metod | Yetki | Açıklama |
| :--- | :--- | :--- | :--- |
| `/` | `GET` | Herkese Açık (İşlem için Token) | Yerleşik Web Kontrol Paneli ve canlı fon test arayüzü. |
| `/health` | `GET` | Herkese Açık | Sunucu sağlık kontrolü; sürüm, çalışma süresi, kimlik doğrulamanın açık olup olmadığı ve canlı veri çekim zaman damgalarını döndürür. |
| `/toplu_fiyat?kodlar=GTL,KZL` | `GET` | `X-Api-Key` | Virgülle ayrılmış fon kodlarının son birim fiyatlarını döndürür (`&force=1` önbelleği atlayarak canlı çekim yapar ve `FORCE_COOLDOWN_SEC` süresine tabidir). Kısmi TEFAS kesintilerinde yanlış `KOD YOK` uyarısı üretilmez, çözülemeyen fonlar `"HATA"` değeriyle gelir; tam kesinti veya hız sınırında `503` ve `Retry-After` başlığı döner. |
| `/toplu_degisim?kodlar=GTL,KZL` | `GET` | `X-Api-Key` | Virgülle ayrılmış fon kodlarının günlük yüzde değişim oranlarını döndürür. |
| `/api/sistem_durumu` | `GET` | `X-Api-Key` | Önbellekteki kayıt sayısı, çalışma süresi (uptime), RAM kullanımı ve yapılandırma özeti. |
| `/api/panel_test` | `GET` | `X-Api-Key` | Web yönetim paneli üzerinden canlı fon sorgulama testi. |
| `/api/cache_temizle` | `POST` | `X-Api-Key` | Sunucu bellek önbelleğini temizler. |

```bash
curl -H "X-Api-Key: GIZLI_ANAHTAR" \
  "[https://SIZIN-SERVIS-ADINIZ.onrender.com/toplu_fiyat?kodlar=GTL,KZL,AFT](https://SIZIN-SERVIS-ADINIZ.onrender.com/toplu_fiyat?kodlar=GTL,KZL,AFT)"
```

---

## Stopaj, Vergi ve İstisnai Fon Tasfiyesi Rehberi

1. **Gerçekleşen Satışlar:** Satış satırında `TUTAR` (`F`) alanına hesabınıza **net yatan tutarı**, `STOPAJ` (`H`) alanına kesilen vergi tutarını girin (bilgi amaçlıdır, kârdan ikinci kez düşülmez).
2. **Nakit Temettü / Kupon:** Varsayılan ayarda (`TEMETTU_MALIYET_DUSUR: true`) nakit temettüler kalan lotların birim maliyetini düşürür; birim maliyeti değiştirmemesini isterseniz `CONFIG` içinden `false` yapabilirsiniz.
3. **İstisnai Fon Tasfiyesi:**
   - **Manuel işaretleme:** `İŞLEM TÜRÜ` (`C`), `ADET` ve `FİYAT` alanlarını boş bırakıp tahsil edilen nakit tutarı `MANUEL` (`I`) alanına girin. Tasfiye bittiğinde fon kodunu `ANA_SAYFA` üst satırından kaldırıp **🧹 Bitenleri Arşivle** çalıştırın.
   - **Açık `Tasfiye` türü:** `C` sütununa doğrudan `Tasfiye` yazıldığında fon, `ANA_SAYFA` üst satırından kaldırılmayı beklemeden arşivlenir (`ADET` boş/0 ise FIFO stoku sıfırlanır; kısmi düşüşlerde `Tasfiye` yerine `Satış` kullanın — `bitenleriArsivle` içindeki koruma kısmi tasfiyelerin erken kapatılmasını önler).
   - **Not:** `C` sütunu ile `MANUEL` sütunu boş bırakılıp yalnızca `ADET` veya `TUTAR` girilmiş satırlar artık tasfiye sayılmaz; güvenlik için arşivleme durdurularak uyarı verilir.

---

## Periyodik Tablo Bakım Takvimi

- **Her Ayın 1'inde:** `PORTFÖY_DETAY` sağ üst tablosunda (`AC2`, `AE2:AE6`, `AF2`) önceki ayın kapanış değerlerini **Değer Olarak (`Ctrl+Shift+V`)** yeni aya devredin.
- **Her Ayın 3'ünde:** `ANA_SAYFA!B27:C27` hücrelerine güncel TÜİK ve ENAG aylık enflasyon oranlarını girin.
- **Ay Sonu Kapanışta:** Menüden **📆 Aylık Performans Mühürle** çalıştırın.
- **Yılbaşı Devrinde (1 Ocak):** `PORTFÖY_DETAY!B2:B6` kategori milatlarını ve `ANA_SAYFA!G16` / `AB2` yılbaşı sermaye değerlerini güncelleyip en son `ANA_SAYFA!AB1` tarihini yeni yıla çevirin.

---

## Sorun Giderme ve Sıkça Sorulan Sorular (SSS)

- **Hücrede `#ERROR! Geçersiz işlem türü` yazıyor:** `DATA!C:C` sütununda izin verilen türler (`Alış`, `Alım`, `Satış`, `Satım`, `Temettü`, `Kupon`, `Bedelsiz`, `Tasfiye`) dışında bir ifade yazılmıştır. Üst menüdeki `dataDogrulamaKur` aracını çalıştırarak açılır liste doğrulaması ekleyebilirsiniz.
- **Arşivlemede "işlem türü boş bırakılmış ancak adet/tutar girilmiş" uyarısı çıkıyor:** İlgili satırda `DATA!C` ve `MANUEL` (`I`) boşken `ADET` veya `TUTAR` doludur. Uygun işlem türünü seçin (ör. `Alış`, `Satış`, `Tasfiye`) veya manuel tasfiye tutarını `I` sütununa taşıyın.
- **Fiyat yerine `HATA` görünüyor veya sunucu `502` / `503` / `504` dönüyor:** TEFAS dakikada 6 istek sınırı uygular ve canlı yenileme (`force=1`) isteklerinde `FORCE_COOLDOWN_SEC` (varsayılan 45 sn) bekleme devrededir. Yenile düğmesine art arda basmayın, `Retry-After` süresi kadar (varsayılan 60 sn) bekleyin. Kısmi kesintilerde yanlış `KOD YOK` uyarısı üretilmez; bağlantı sorunları `403`, `502`, `503` ve `504` için açıklayıcı mesajlarla raporlanır ve tablo bu sırada son iyi değeri `(Yedek)` etiketiyle gösterir.
- **Hücrede `YETKİSİZ (403)` yazıyor:** Render'daki `ADMIN_TOKEN` ile Apps Script'teki `API_KEY` (Script Properties veya yedek olarak `CONFIG.API_KEY`) uyuşmuyor.
- **İlk açılışta zaman aşımı veya `(Yedek)` etiketi görünüyor:** Render ücretsiz servisi uykudan uyanıyor olabilir. `apiUyandir` tetikleyicisini 10–15 dakikada bir çalışacak şekilde kurun.

---

## Teşekkürler, Güvenlik ve Lisans

- **Veri Sağlayıcı Kütüphane:** Bu projenin TEFAS veri çekme katmanı, açık kaynaklı **[pytefas](https://github.com/mirzazad/pytefas)** kütüphanesi üzerine inşa edilmiştir. Katkılarından dolayı `pytefas` geliştiricilerine teşekkür ederiz.
- **Geliştirme Şeffaflığı:** Bu yazılımın mimari tasarımı, hata ayıklama süreçleri ve dokümantasyonu yapay zeka araçlarından destek alınarak geliştirilmiştir.
- **Güvenlik:** Güvenlik açığı bildirimleri için [SECURITY.md](SECURITY.md) dosyasını inceleyin.
- **Gizlilik:** Kişisel portföy verileriniz yalnızca kendi Google Drive hesabınızdaki E-Tablo içinde tutulur; API sunucusu hiçbir kullanıcı işlemi veya bakiye verisi kaydetmez.

**Lisans:** Bu yazılım **GNU Affero General Public License v3.0 (`AGPL-3.0`)** ile lisanslanmıştır.
