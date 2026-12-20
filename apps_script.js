/**
- TEFAS Sheets Bridge & Portföy Yönetim Motoru (v7.1.4)
- Geliştirici: Haktan Eren Koçan (haktanerenkocan@gmail.com)
- Lisans: GNU Affero General Public License v3.0 (AGPL-3.0)
 *
- Kurulum Notu:
- - Kendi kişisel tablonuzda CONFIG.API_URL alanını doldurun.
- - API anahtarınızı kod yerine Apps Script -> Proje Ayarları -> Komut Dosyası
-   Özellikleri (Script Properties) bölümüne "API_KEY" adıyla eklemeniz önerilir
-   (boş bırakılırsa CONFIG.API_KEY kullanılır).
- - Kurulum sonrası menüden "Veri Doğrulama Kur (DATA)" çalıştırarak DATA
-   sayfasındaki dinamik işlem türü açılır listesini ve temel kuralları etkinleştirebilirsiniz.
- - Açık kaynak şablon paylaşımında API alanlarını varsayılan/boş bırakın.
 */

/* ============================================================
0. MERKEZİ YAPILANDIRMA (CONFIG)
   ============================================================ */
var CONFIG = {
  // 1. API & GÜVENLİK AYARLARI
  API_URL: "https://SİZİN-RENDER-ADINIZ.onrender.com/",
  API_KEY: "",                   // Tercihen Script Properties ("API_KEY") kullanın; yedek olarak buraya yazılabilir
  MENU_NAME: "📊 Portföy Yöneticisi",
  REFRESH_CELL: "Y1",

  // 2. GOOGLE 30 SN SÜRE BÜTÇESİ & ÖNBELLEK AYARLARI
  FIRST_TRY_TIMEOUT_MS: 12000,   // İlk deneme: Render soğuk başlangıç (cold start) için 12 sn
  RETRY_TIMEOUT_MS: 4500,        // Sonraki denemeler: 4.5 sn
  MAX_TOTAL_BUDGET_MS: 20000,    // Toplam fonksiyon süre bütçesi (20 sn - Google 30 sn limitine karşı)
  MAX_RETRIES: 3,
  BASE_RETRY_DELAY: 600,
  FRESH_CACHE_SEC: 900,          // 15 dakika taze önbellek (yalnızca tam canlı çekimde yazılır)
  BACKUP_CACHE_SEC: 21600,       // 6 saat fon bazlı kalkan önbellek (Google CacheService üst sınırı)

  // 3. MUHASEBE & OTOMASYON TERCİHLERİ
  TIMEZONE: "GMT+3",             // Standart saat dilimi (Türkiye - UTC+3)
  TEMETTU_MALIYET_DUSUR: true,   // Nakit temettü/kupon ödemesi kalan lotların maliyetini düşürsün mü?
  LOG_LEVEL: 3,                  // 1: ERROR, 2: WARN, 3: INFO, 4: DEBUG
  SLEEP_START_HOUR: 2,           // Gece 02:00 - 08:00 arası otomatik tetikleyicileri duraklatır
  SLEEP_END_HOUR: 8,

  // 4. SAYFA & HÜCRE EŞLEŞTİRMELERİ
  SHEETS: {
    MAIN: "ANA_SAYFA",
    DATA: "DATA",
    ARCHIVE: "ARSIV",
    CLOSED: "BITEN_ISLEMLER",
    XIRR: "XIRR_LOG"
  },
  CELLS: {
    NET_WORTH: "P13",            // Net portföy değeri (TRY)
    GROSS_WORTH: "L4",           // Brüt varlık değeri (TRY)
    DEBT: "M31",                 // Aktif borç / emanet (TRY)
    USD_RATE: "N2",              // Güncel USD/TRY kuru
    PURE_RETURN: "AB8",          // Aylık saf getiri oranı
    XIRR_GROSS: "J2",            // Brüt XIRR (XIRR_LOG sayfasında)
    XIRR_NET: "K2"               // Net XIRR (XIRR_LOG sayfasında)
  },

  // 5. İSTEĞE BAĞLI GOOGLE DRIVE YEDEKLEME AYARLARI (opsiyonel_drive_yedek.gs ile kullanılır)
  BACKUP_FOLDER_NAME: "PYS Yedek Arşivi",
  BACKUP_RETENTION_DAYS: 7
};

var AYLAR_TR = [
  "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
  "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"
];

var IZINLI_ISLEM_TURLERI = [
  "Alış", "Satış", "Temettü", "Kupon", "Bedelsiz", "Tasfiye"
];

function getApiKey_() {
  try {
    var propKey = PropertiesService.getScriptProperties().getProperty("API_KEY");
    if (propKey && String(propKey).trim() !== "") {
      return String(propKey).trim();
    }
  } catch (err) {
    LOG.warn("Script Properties okunamadı, CONFIG.API_KEY kullanılacak: " + err.message);
  }
  return (CONFIG.API_KEY && String(CONFIG.API_KEY).trim() !== "")
    ? String(CONFIG.API_KEY).trim()
    : "";
}

function getAuthHeaders() {
  var headers = {};
  var apiKey = getApiKey_();
  if (apiKey !== "") {
    headers["X-Api-Key"] = encodeURIComponent(apiKey);
  }
  return headers;
}

/* ============================================================
1. MENÜ
   ============================================================ */
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu(CONFIG.MENU_NAME)
    .addItem('🧹 Bitenleri Arşivle', 'bitenleriArsivle')
    .addItem('📈 Günlük Kayıt Al', 'gunlukKayit')
    .addItem('📆 Aylık Performans Mühürle', 'aylikPerformansKaydet')
    .addSeparator()
    .addItem('🔄 Fiyatları Yenile (Canlı)', 'otomatikYenile')
    .addItem('⚡ Sunucuyu Uyandır', 'apiUyandir')
    .addItem('💾 Drive Yedeği Al', 'driveYedekTetikle')
    .addSeparator()
    .addItem('✅ Veri Doğrulama Kur (DATA)', 'dataDogrulamaKur')
    .addToUi();
}

function driveYedekTetikle() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  if (typeof otomatikYedekAlVeTemizle === "function") {
    otomatikYedekAlVeTemizle();
  } else {
    safeToast_(
      ss,
      "Drive yedekleme modülü bu şablona dahil değildir. İsterseniz depodaki 'opsiyonel_drive_yedek.gs' dosyasını Apps Script projenize ekleyerek kullanabilirsiniz.",
      CONFIG.MENU_NAME,
      7
    );
  }
}

/* ============================================================
2. GELİŞMİŞ LOG SİSTEMİ
   ============================================================ */
var LOG = {
  debug: function(msg) { if (CONFIG.LOG_LEVEL >= 4) Logger.log("[DEBUG] " + msg); },
  info:  function(msg) { if (CONFIG.LOG_LEVEL >= 3) Logger.log("[INFO] " + msg); },
  warn:  function(msg) { if (CONFIG.LOG_LEVEL >= 2) Logger.log("[WARN] " + msg); },
  error: function(msg) { if (CONFIG.LOG_LEVEL >= 1) Logger.log("[ERROR] " + msg); }
};

/* ============================================================
3. YARDIMCI FONKSİYONLAR
   ============================================================ */
function safeToast_(ss, msg, title, seconds, isTrigger) {
  if (isTrigger || !ss) return;
  try {
    ss.toast(msg, title || CONFIG.MENU_NAME, seconds || 4);
  } catch (err) {
    LOG.debug("Toast gösterilemedi: " + err.message);
  }
}

function isPlaceholderApiUrl_(url) {
  if (!url || typeof url !== "string") return true;
  var trimmed = url.trim();
  if (trimmed === "" || !/^https?:\/\//i.test(trimmed)) return true;
  var upper = trimmed.toLocaleUpperCase("tr-TR");
  return (
    upper.indexOf("SİZİN-RENDER-ADINIZ") !== -1 ||
    upper.indexOf("SIZIN-RENDER-ADINIZ") !== -1 ||
    upper.indexOf("YOUR-RENDER") !== -1
  );
}

function md5Hex(metin) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.MD5, metin)
    .map(function(c) { return (c < 0 ? c + 256 : c).toString(16).padStart(2, "0"); })
    .join("");
}

/**
- Türkçe ("1.234,56") ve uluslararası ("1,234.56" / "0.150563") sayı metinlerini güvenle ayrıştırır.
 */
function safeParseFloat(v) {
  if (v === null || v === undefined || v === "") return 0;
  if (typeof v === "number") return isNaN(v) ? 0 : v;

  var s = String(v).replace(/[^0-9,.-]/g, "").trim();
  if (!s || s === "-" || s === "." || s === ",") return 0;

  var lastComma = s.lastIndexOf(",");
  var lastDot = s.lastIndexOf(".");

  if (lastComma !== -1 && lastDot !== -1) {
    if (lastComma > lastDot) {
      s = s.replace(/\./g, "").replace(",", ".");
    } else {
      s = s.replace(/,/g, "");
    }
  } else if (lastComma !== -1) {
    var commaCount = (s.match(/,/g) || []).length;
    s = commaCount > 1 ? s.replace(/,/g, "") : s.replace(",", ".");
  } else if (lastDot !== -1) {
    var dotCount = (s.match(/\./g) || []).length;
    if (dotCount > 1) s = s.replace(/\./g, "");
  }

  var n = parseFloat(s);
  return isNaN(n) ? 0 : n;
}

/**
- Performans mühürleme için hücre değerinin geçerli sonlu bir sayı olduğunu doğrular.
- Boş hücreleri, tablo hata kodlarını (#N/A, #DIV/0! vb.) ve metinleri reddeder; null döndürür.
- "2,64%" veya "%2,64" biçimindeki yüzde metinlerini 0.0264 olarak normalize eder.
 */
function parseValidMetric_(val) {
  if (val === null || val === undefined || val === "" || typeof val === "boolean") {
    return null;
  }
  if (typeof val === "number") {
    return isFinite(val) ? val : null;
  }
  if (typeof val === "string") {
    var s = val.trim();
    if (s === "") return null;

    var isPercent = false;
    var temiz = s;
    if (temiz.charAt(temiz.length - 1) === "%") {
      isPercent = true;
      temiz = temiz.slice(0, -1).trim();
    } else if (/^[+-]?\s*%/.test(temiz)) {
      isPercent = true;
      temiz = temiz.replace("%", "").trim();
    }

    temiz = temiz.replace(/^\s*([+-])\s+/, "$1");

    if (!/^[+-]?(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d+)?$|^[+-]?[.,]\d+$/.test(temiz)) {
      return null;
    }

    var num = safeParseFloat(temiz);
    if (!isFinite(num)) return null;
    return isPercent ? (num / 100) : num;
  }
  return null;
}

/**
- Türkçe karakter duyarlı işlem türü normalleştirici.
- İzin verilen türler dışındaki girişler için "BILINMEYEN" döndürür.
 */
function normalizeIslemTuru(rawTip) {
  var s = String(rawTip || "").trim();
  if (!s) return "BOS";

  var upper = s.toLocaleUpperCase("tr-TR")
    .replace(/Ç/g, "C")
    .replace(/Ğ/g, "G")
    .replace(/İ/g, "I")
    .replace(/I/g, "I")
    .replace(/Ö/g, "O")
    .replace(/Ş/g, "S")
    .replace(/Ü/g, "U")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/\s+/g, " ");

  if (upper === "ALIS" || upper === "ALIM") return "ALIS";
  if (upper === "SATIS" || upper === "SATIM") return "SATIS";
  if (upper === "TEMETTU" || upper === "KUPON") return "TEMETTU";
  if (upper === "BEDELSIZ" || upper === "BEDELSIZ PAY") return "BEDELSIZ";
  if (upper === "TASFIYE") return "TASFIYE";

  return "BILINMEYEN";
}

function parseDateFlexible(d) {
  if (!d) return new Date(0);
  if (d instanceof Date && !isNaN(d.getTime())) return d;
  var s = String(d).trim();
  var m = s.match(/^(\d{1,2})[\.\/-](\d{1,2})[\.\/-](\d{2}|\d{4})$/);
  if (m) {
    var gun = Number(m[1]);
    var ay = Number(m[2]);
    var yil = Number(m[3]);
    if (m[3].length === 2) {
      yil = (yil >= 70) ? (1900 + yil) : (2000 + yil);
    }
    var dt = new Date(yil, ay - 1, gun);
    if (dt.getFullYear() === yil && dt.getMonth() === (ay - 1) && dt.getDate() === gun) {
      return dt;
    }
    return new Date(0);
  }
  var parsed = new Date(s);
  return !isNaN(parsed.getTime()) ? parsed : new Date(0);
}

function formatEpochTr_(epochMs) {
  if (!epochMs || isNaN(epochMs)) return "";
  return Utilities.formatDate(new Date(Number(epochMs)), CONFIG.TIMEZONE || "GMT+3", "dd.MM.yyyy HH:mm");
}

function formatAgeTr_(diffMs) {
  if (diffMs < 0) diffMs = 0;
  var totalMin = Math.floor(diffMs / 60000);
  if (totalMin < 1) return "Az önce";
  if (totalMin < 60) return totalMin + " dk önce";
  var hours = Math.floor(totalMin / 60);
  var mins = totalMin % 60;
  return mins > 0 ? (hours + " sa " + mins + " dk önce") : (hours + " sa önce");
}

/* ============================================================
4. BULK API + 20 SN BÜTÇE + FON BAZLI KALKAN CACHE + 2B ARALIK
   ============================================================ */
/**
- TEFAS verilerini toplu çeker; dikey, yatay veya 2B aralık düzenini korur ve
- her fon kodunu bağımsız yedek önbellekte saklar.
- @param {Range} fonKodlariAraligi Fon kodlarının bulunduğu hücre aralığı (Örn: B1:E1 veya A2:A10)
- @param {string} tip "fiyat" veya "degisim"
- @param {any} refresh Yenileme tetikleyici hücre referansı (Örn: $Y$1)
- @customfunction
 */
function FON_TOPLU_CEK(fonKodlariAraligi, tip, refresh) {
  if (fonKodlariAraligi === null || fonKodlariAraligi === undefined || fonKodlariAraligi === "") {
    return "";
  }

  var baslangicMs = Date.now();
  var is2D = Array.isArray(fonKodlariAraligi);
  var grid = is2D
    ? fonKodlariAraligi.map(function(row) {
        var r = Array.isArray(row) ? row : [row];
        return r.map(function(cell) {
          return cell !== null && cell !== undefined ? String(cell).trim().toUpperCase() : "";
        });
      })
    : [[String(fonKodlariAraligi).trim().toUpperCase()]];

  var benzersizKodlar = [];
  var gorulen = {};
  for (var r = 0; r < grid.length; r++) {
    for (var c = 0; c < grid[r].length; c++) {
      var k = grid[r][c];
      if (k !== "" && !gorulen[k]) {
        gorulen[k] = true;
        benzersizKodlar.push(k);
      }
    }
  }

  function mapGrid(dataObj) {
    var sonuc = grid.map(function(row) {
      return row.map(function(kod) {
        if (kod === "") return "";
        var val = dataObj[kod];
        if (val === undefined || val === null) return "KOD YOK";
        if (typeof val === "string") return val;
        return Number(val);
      });
    });
    return is2D ? sonuc : sonuc[0][0];
  }

  if (benzersizKodlar.length === 0) {
    return mapGrid({});
  }

  if (isPlaceholderApiUrl_(CONFIG.API_URL)) {
    LOG.warn("CONFIG.API_URL henüz yapılandırılmamış. Lütfen kendi Render API adresinizi girin.");
    var kurulumBekliyor = {};
    for (var p = 0; p < benzersizKodlar.length; p++) {
      kurulumBekliyor[benzersizKodlar[p]] = "Bağlantı bekleniyor";
    }
    return mapGrid(kurulumBekliyor);
  }

  var endpoint = tip === "fiyat" ? "toplu_fiyat" : "toplu_degisim";
  var kodlarString = benzersizKodlar.join(",");
  var baseUrl = CONFIG.API_URL.replace(/\/+$/, "") + "/";

  var refreshTag = (refresh !== undefined && refresh !== null && String(refresh).trim() !== "")
    ? String(refresh).trim()
    : "0";
  var isForceRefresh = refreshTag.indexOf("FORCE_") === 0;
  var url = baseUrl + endpoint + "?kodlar=" + encodeURIComponent(kodlarString) + (isForceRefresh ? "&force=1" : "");

  var rawFreshKey = "FRESH_" + endpoint + "_" + refreshTag + "_" + kodlarString;
  var cacheKey = rawFreshKey.length > 200 ? "FRESH_" + md5Hex(rawFreshKey) : rawFreshKey;

  var cache = CacheService.getScriptCache();
  if (!isForceRefresh) {
    var cachedData = cache.get(cacheKey);
    if (cachedData) {
      LOG.debug("Taze veriler Cache'ten çekildi: " + endpoint);
      return mapGrid(JSON.parse(cachedData));
    }
  }

  var beklemeSuresi = CONFIG.BASE_RETRY_DELAY;
  var yetkisiz = false;

  for (var i = 0; i < CONFIG.MAX_RETRIES; i++) {
    var gecenMs = Date.now() - baslangicMs;
    var kalanButceMs = CONFIG.MAX_TOTAL_BUDGET_MS - gecenMs;

    if (kalanButceMs < 2500) {
      LOG.warn("20 sn yürütme bütçesi sınırına yaklaşıldı, yedek önbelleğe geçiliyor.");
      break;
    }

    var hedefTimeout = (i === 0) ? CONFIG.FIRST_TRY_TIMEOUT_MS : CONFIG.RETRY_TIMEOUT_MS;
    var istekTimeoutMs = Math.min(hedefTimeout, Math.max(2000, kalanButceMs - 1000));

    try {
      LOG.info("API çağrısı yapılıyor. Deneme: " + (i + 1));

      var res = UrlFetchApp.fetch(url, {
        muteHttpExceptions: true,
        timeoutInMillis: istekTimeoutMs,
        headers: getAuthHeaders()
      });

      var responseCode = res.getResponseCode();

      if (responseCode === 200) {
        var responseText = res.getContentText();
        var parsed = JSON.parse(responseText);
        var cekimEpoch = String(Date.now());

        var yedekHaritasi = {};
        var birlesikSonuc = {};
        var eksikYedekAnahtarlari = [];
        var yedekKullanildiMi = false;

        for (var j = 0; j < benzersizKodlar.length; j++) {
          var fk = benzersizKodlar[j];
          var deger = parsed[fk];
          var bKey = "BACKUP_" + endpoint + "_" + fk;
          var tsKey = "BACKUP_TS_" + fk;

          if (typeof deger === "number" && !isNaN(deger)) {
            birlesikSonuc[fk] = deger;
            yedekHaritasi[bKey] = String(deger);
            yedekHaritasi[tsKey] = cekimEpoch;
          } else if (deger === "HATA") {
            yedekKullanildiMi = true;
            eksikYedekAnahtarlari.push(bKey);
            birlesikSonuc[fk] = "HATA";
          } else {
            birlesikSonuc[fk] = deger !== undefined ? deger : "KOD YOK";
          }
        }

        if (eksikYedekAnahtarlari.length > 0) {
          var kurtarilanlar = cache.getAll(eksikYedekAnahtarlari);
          for (var m = 0; m < benzersizKodlar.length; m++) {
            var kodAdi = benzersizKodlar[m];
            var kurtarmaKey = "BACKUP_" + endpoint + "_" + kodAdi;
            if (birlesikSonuc[kodAdi] === "HATA" && kurtarilanlar[kurtarmaKey] !== undefined && kurtarilanlar[kurtarmaKey] !== null) {
              birlesikSonuc[kodAdi] = Number(kurtarilanlar[kurtarmaKey]);
            }
          }
        }

        if (Object.keys(yedekHaritasi).length > 0) {
          cache.putAll(yedekHaritasi, CONFIG.BACKUP_CACHE_SEC);
        }

        // Yedekten kurtarılan eski veriyi ASLA taze önbelleğe yazma
        if (!yedekKullanildiMi) {
          cache.put(cacheKey, JSON.stringify(birlesikSonuc), CONFIG.FRESH_CACHE_SEC);
        }

        LOG.info("API verisi alındı" + (yedekKullanildiMi ? " (kısmi yedek devrede)." : " ve taze önbelleğe yazıldı."));
        return mapGrid(birlesikSonuc);
      } else if (responseCode === 403) {
        LOG.error("API Yetkilendirme Hatası (403). API_KEY (Script Properties / CONFIG) değerini kontrol edin.");
        yetkisiz = true;
        break;
      } else if (responseCode === 429) {
        var retryAfterSec = 0;
        try {
          var resHeaders = res.getAllHeaders ? res.getAllHeaders() : {};
          for (var hk in resHeaders) {
            if (Object.prototype.hasOwnProperty.call(resHeaders, hk) && hk.toLowerCase() === "retry-after") {
              retryAfterSec = parseInt(resHeaders[hk], 10) || 0;
              break;
            }
          }
          if (!retryAfterSec) {
            var body429 = JSON.parse(res.getContentText() || "{}");
            if (body429 && body429.retry_after) {
              retryAfterSec = Number(body429.retry_after) || 0;
            }
          }
        } catch (ignore) {}

        if (retryAfterSec > 4) {
          LOG.warn("API bekleme/cooldown süresinde (429, " + retryAfterSec + " sn). Yedek önbelleğe geçiliyor.");
          break;
        }

        LOG.warn("API limitine takıldı (429). Ekstra bekleniyor...");
        beklemeSuresi *= 2.5;
        throw new Error("429 Rate Limit");
      } else if (responseCode >= 400 && responseCode < 500 && responseCode !== 429) {
        LOG.error("Kritik API Hatası (" + responseCode + "). İstek iptal edildi.");
        break;
      } else {
        throw new Error("HTTP " + responseCode);
      }
    } catch (e) {
      LOG.warn("Hata alındı: " + e.message);
      if (i < CONFIG.MAX_RETRIES - 1) {
        var uykuMs = Math.min(beklemeSuresi, Math.max(0, CONFIG.MAX_TOTAL_BUDGET_MS - (Date.now() - baslangicMs) - 2500));
        if (uykuMs > 0) {
          Utilities.sleep(uykuMs);
        }
        beklemeSuresi *= 2;
      }
    }
  }

  if (yetkisiz) {
    var authHata = {};
    for (var u = 0; u < benzersizKodlar.length; u++) {
      authHata[benzersizKodlar[u]] = "YETKİSİZ (403)";
    }
    return mapGrid(authHata);
  }

  LOG.error("API yanıt vermedi. Fon bazlı Yedek Cache (Kalkan) devrede.");
  var backupKeys = benzersizKodlar.map(function(fk) { return "BACKUP_" + endpoint + "_" + fk; });
  var backupMap = cache.getAll(backupKeys);
  var fallbackSonuc = {};

  for (var n = 0; n < benzersizKodlar.length; n++) {
    var fKod = benzersizKodlar[n];
    var key = "BACKUP_" + endpoint + "_" + fKod;
    if (backupMap[key] !== undefined && backupMap[key] !== null) {
      fallbackSonuc[fKod] = Number(backupMap[key]);
    } else {
      fallbackSonuc[fKod] = "Bağlantı bekleniyor";
    }
  }

  return mapGrid(fallbackSonuc);
}

/**
- Aralıktaki en eski fon verisinin ne zaman canlı çekildiğini döndürür.
- @param {Range} fonKodlariAraligi Fon kodları aralığı (Örn: B1:E1)
- @param {any} refresh Yenileme tetikleyici hücre referansı (Örn: $Y$1)
- @customfunction
 */
function VERI_ZAMANI(fonKodlariAraligi, refresh) {
  if (!fonKodlariAraligi) return "-";
  var liste = Array.isArray(fonKodlariAraligi) ? fonKodlariAraligi.flat() : [fonKodlariAraligi];
  var tsKeys = [];
  var gorulen = {};

  for (var i = 0; i < liste.length; i++) {
    var k = liste[i] !== null && liste[i] !== undefined ? String(liste[i]).trim().toUpperCase() : "";
    if (k !== "" && !gorulen[k]) {
      gorulen[k] = true;
      tsKeys.push("BACKUP_TS_" + k);
    }
  }

  if (tsKeys.length === 0) return "-";
  var cache = CacheService.getScriptCache();
  var kayitlar = cache.getAll(tsKeys);
  var zamanlarMs = [];

  for (var j = 0; j < tsKeys.length; j++) {
    var num = Number(kayitlar[tsKeys[j]]);
    if (num && !isNaN(num)) {
      zamanlarMs.push(num);
    }
  }

  if (zamanlarMs.length === 0) return "Bağlantı bekleniyor";

  var enEskiMs = Math.min.apply(null, zamanlarMs);
  var bicimli = formatEpochTr_(enEskiMs);
  var eskiMi = (Date.now() - enEskiMs) > (CONFIG.FRESH_CACHE_SEC * 1000);

  return eskiMi ? (bicimli + " (Yedek)") : bicimli;
}

/**
- Aralıktaki en eski fon verisinin yaşını insan okunur biçimde döndürür ("12 dk önce" gibi).
- @param {Range} fonKodlariAraligi Fon kodları aralığı (Örn: B1:E1)
- @param {any} refresh Yenileme tetikleyici hücre referansı (Örn: $Y$1)
- @customfunction
 */
function VERI_YASI(fonKodlariAraligi, refresh) {
  if (!fonKodlariAraligi) return "-";
  var liste = Array.isArray(fonKodlariAraligi) ? fonKodlariAraligi.flat() : [fonKodlariAraligi];
  var tsKeys = [];
  var gorulen = {};

  for (var i = 0; i < liste.length; i++) {
    var k = liste[i] !== null && liste[i] !== undefined ? String(liste[i]).trim().toUpperCase() : "";
    if (k !== "" && !gorulen[k]) {
      gorulen[k] = true;
      tsKeys.push("BACKUP_TS_" + k);
    }
  }

  if (tsKeys.length === 0) return "-";
  var cache = CacheService.getScriptCache();
  var kayitlar = cache.getAll(tsKeys);
  var zamanlarMs = [];

  for (var j = 0; j < tsKeys.length; j++) {
    var num = Number(kayitlar[tsKeys[j]]);
    if (num && !isNaN(num)) {
      zamanlarMs.push(num);
    }
  }

  if (zamanlarMs.length === 0) {
    return isPlaceholderApiUrl_(CONFIG.API_URL) ? "Bağlantı bekleniyor" : "Veri yok";
  }

  var enEskiMs = Math.min.apply(null, zamanlarMs);
  var yasMs = Date.now() - enEskiMs;
  var etiket = formatAgeTr_(yasMs);

  return yasMs > (CONFIG.FRESH_CACHE_SEC * 1000) ? (etiket + " (Yedek)") : etiket;
}

/* ============================================================
5. ONEDIT (TARİH, KATEGORİ & DİNAMİK İŞLEM TÜRÜ AÇILIR LİSTESİ)
   ============================================================ */
function onEdit(e) {
  try {
    if (!e || !e.range) return;

    var range = e.range;
    var sheet = range.getSheet();

    if (sheet.getName() !== CONFIG.SHEETS.DATA || range.getColumn() !== 2 || range.getRow() < 2) return;

    var row = range.getRow();
    var fonKodu = String(range.getValue() || "").toUpperCase().trim();
    var tarihCell = sheet.getRange(row, 1);
    var turCell = sheet.getRange(row, 3);
    var kategoriCell = sheet.getRange(row, 7);

    if (fonKodu === "") {
      tarihCell.clearContent();
      turCell.clearContent();
      turCell.clearDataValidations();
      kategoriCell.clearContent();
      return;
    }

    // Tarih boşsa bugünü yaz
    if (!tarihCell.getValue()) {
      var p = Utilities.formatDate(new Date(), CONFIG.TIMEZONE || "GMT+3", "yyyy-MM-dd").split("-");
      tarihCell.setValue(new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2])));
    }

    // Sadece bu satırın C sütununa açılır liste ekle
    var turKurali = SpreadsheetApp.newDataValidation()
      .requireValueInList(IZINLI_ISLEM_TURLERI, true)
      .setAllowInvalid(true)
      .setHelpText("İzin verilen türlerden birini seçin: " + IZINLI_ISLEM_TURLERI.join(", ") + ".")
      .build();
    turCell.setDataValidation(turKurali);

    // Kategori eşleştir
    var ana = e.source.getSheetByName(CONFIG.SHEETS.MAIN) || e.source.getSheets()[0];
    if (ana) {
      var lastRow = ana.getLastRow();
      if (lastRow < 2) return;

      var kodlar = ana.getRange("A2:A" + lastRow).getValues();
      var kategoriler = ana.getRange("W2:W" + lastRow).getValues();
      var fonMap = {};

      for (var i = 0; i < kodlar.length; i++) {
        var kod = String(kodlar[i][0] || "").toUpperCase().trim();
        if (kod) {
          fonMap[kod] = kategoriler[i][0] || "Bilinmiyor";
        }
      }

      kategoriCell.setValue(fonMap[fonKodu] || "Bilinmiyor");
    }
  } catch (err) {
    LOG.error("onEdit hatası: " + err.message);
  }
}

/* ============================================================
6. FIFO MALİYET MOTORU (TEMETTÜ, KUPON, BEDELSİZ & TASFİYE DESTEKLİ)
   ============================================================ */
/**
- FIFO yöntemiyle elde kalan lotların ağırlıklı ortalama maliyetini hesaplar.
- @param {string} fonKodu Hesaplanacak fon kodu
- @param {Range} dataVerisi Aktif işlemler aralığı (DATA!A2:G)
- @param {Range} bitenVerisi İsteğe bağlı kapanan işlemler aralığı (BITEN_ISLEMLER!A2:G)
- @customfunction
 */
function FIFO_MALIYET(fonKodu, dataVerisi, bitenVerisi) {
  if (!fonKodu || !dataVerisi) return 0;

  var rows = [];
  if (Array.isArray(bitenVerisi)) rows = rows.concat(bitenVerisi);
  if (Array.isArray(dataVerisi)) rows = rows.concat(dataVerisi);

  var kod = String(fonKodu).toUpperCase().trim();

  var islemler = rows
    .filter(function(r) { return r[1] && String(r[1]).toUpperCase().trim() === kod; })
    .map(function(r, idx) { return { row: r, idx: idx }; })
    .sort(function(a, b) {
      var diff = parseDateFlexible(a.row[0]) - parseDateFlexible(b.row[0]);
      return diff !== 0 ? diff : (a.idx - b.idx);
    });

  var stok = [];

  for (var i = 0; i < islemler.length; i++) {
    var r = islemler[i].row;
    var tur = normalizeIslemTuru(r[2]);
    var adet = safeParseFloat(r[3]);
    var fiyat = safeParseFloat(r[4]);
    var tutar = r.length > 5 ? safeParseFloat(r[5]) : (adet * fiyat);

    if (tur === "BOS") continue;

    if (tur === "BILINMEYEN") {
      throw new Error("Geçersiz işlem türü ('" + r[2] + "'). İzin verilenler: Alış, Alım, Satış, Satım, Temettü, Kupon, Bedelsiz, Tasfiye.");
    }

    if (tur === "ALIS") {
      if (adet > 0) {
        var birimFiyat = fiyat > 0 ? fiyat : (tutar > 0 ? tutar / adet : 0);
        stok.push({ a: adet, f: birimFiyat });
      }
    } else if (tur === "BEDELSIZ") {
      if (adet > 0) {
        stok.push({ a: adet, f: 0 });
      }
    } else if (tur === "TEMETTU") {
      if (adet > 0 && tutar === 0) {
        stok.push({ a: adet, f: 0 });
      } else if (CONFIG.TEMETTU_MALIYET_DUSUR && tutar > 0 && stok.length > 0) {
        var kalanTutar = tutar;
        for (var k = 0; k < stok.length && kalanTutar > 0; k++) {
          var lotMaliyeti = stok[k].a * stok[k].f;
          if (lotMaliyeti > 0) {
            var dusulen = Math.min(lotMaliyeti, kalanTutar);
            stok[k].f = (lotMaliyeti - dusulen) / stok[k].a;
            kalanTutar -= dusulen;
          }
        }
      }
    } else if (tur === "SATIS" || tur === "TASFIYE") {
      if (tur === "TASFIYE" && adet <= 0) {
        stok = [];
      } else {
        while (adet > 0.000001 && stok.length > 0) {
          if (stok[0].a <= adet + 0.000001) {
            adet -= stok[0].a;
            stok.shift();
          } else {
            stok[0].a -= adet;
            adet = 0;
          }
        }
      }
    }
  }

  var tM = 0, tA = 0;
  for (var j = 0; j < stok.length; j++) {
    tM += stok[j].a * stok[j].f;
    tA += stok[j].a;
  }

  return tA > 0.0001 ? tM / tA : 0;
}

/* ============================================================
7. GÜNLÜK KAYIT (GÜVENLİ & TIMEZONE UYUMLU)
   ============================================================ */
function gunlukKayit(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) {
    LOG.warn("Sistem meşgul: Kilit alınamadı.");
    safeToast_(ss, "Sistem şu an meşgul, birkaç saniye sonra tekrar deneyin.", CONFIG.MENU_NAME, 4, e);
    return;
  }

  try {
    var ana = ss.getSheetByName(CONFIG.SHEETS.MAIN) || ss.getSheets()[0];
    var arsiv = ss.getSheetByName(CONFIG.SHEETS.ARCHIVE);

    if (!ana || !arsiv) {
      safeToast_(ss, "ANA_SAYFA veya ARSIV sekmesi bulunamadı!", CONFIG.MENU_NAME, 5, e);
      return;
    }

    var net = safeParseFloat(ana.getRange(CONFIG.CELLS.NET_WORTH).getValue());
    var brut = safeParseFloat(ana.getRange(CONFIG.CELLS.GROSS_WORTH).getValue());

    if (isNaN(net) || isNaN(brut) || net <= 100 || brut <= 100) {
      LOG.error("Kayıt iptal: Veri hatalı veya henüz yüklenmedi.");
      safeToast_(ss, "Portföy değerleri henüz yüklenmediği için kayıt iptal edildi.", CONFIG.MENU_NAME, 5, e);
      return;
    }

    var bugun = new Date();
    var timeZone = CONFIG.TIMEZONE || "GMT+3";
    var islemTarihiStr = Utilities.formatDate(bugun, timeZone, "yyyy-MM-dd");
    var lastRow = arsiv.getLastRow();

    if (lastRow > 1) {
      var sonDeger = arsiv.getRange(lastRow, 1).getValue();
      if (sonDeger instanceof Date) {
        var sonTarihStr = Utilities.formatDate(sonDeger, timeZone, "yyyy-MM-dd");
        if (sonTarihStr === islemTarihiStr) {
          LOG.info("Bugün zaten kayıt var, işlem iptal.");
          safeToast_(ss, "Bugünün günlük kaydı zaten mevcut.", CONFIG.MENU_NAME, 3, e);
          return;
        }
      }
    }

    var borc = safeParseFloat(ana.getRange(CONFIG.CELLS.DEBT).getValue()) || 0;
    var dolar = safeParseFloat(ana.getRange(CONFIG.CELLS.USD_RATE).getValue()) || 1;

    var yeniSatir = lastRow + 1;
    arsiv.getRange(yeniSatir, 1, 1, 6).setValues([[bugun, brut, borc, net, net / dolar, dolar]]);

    arsiv.getRange(yeniSatir, 1).setNumberFormat("dd.mm.yyyy");
    arsiv.getRange(yeniSatir, 2, 1, 3).setNumberFormat('#,##0.00" TRY"');
    arsiv.getRange(yeniSatir, 5).setNumberFormat('$#,##0.00');
    arsiv.getRange(yeniSatir, 6).setNumberFormat('#,##0.00" TRY"');

    LOG.info("Günlük kayıt başarıyla eklendi.");
    safeToast_(ss, "Günlük varlık kaydı arşive eklendi.", CONFIG.MENU_NAME, 3, e);
  } catch (err) {
    LOG.error("gunlukKayit hatası: " + err.message);
    safeToast_(ss, "Günlük kayıt hatası: " + err.message, CONFIG.MENU_NAME, 5, e);
  } finally {
    lock.releaseLock();
  }
}

/* ============================================================
8. ARŞİVLEME (KISMİ TASFİYE KORUMALI), PERFORMANS MÜHÜRÜ & ZAMANLAYICILAR
   ============================================================ */
function bitenleriArsivle(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    safeToast_(ss, "Sistem şu an meşgul, lütfen tekrar deneyin.", CONFIG.MENU_NAME, 4, e);
    return;
  }

  try {
    var ana = ss.getSheetByName(CONFIG.SHEETS.MAIN) || ss.getSheets()[0];
    var data = ss.getSheetByName(CONFIG.SHEETS.DATA);
    var target = ss.getSheetByName(CONFIG.SHEETS.CLOSED);

    if (!data || !target) {
      safeToast_(ss, "DATA veya BITEN_ISLEMLER sayfası bulunamadı!", CONFIG.MENU_NAME, 5, e);
      return;
    }

    if (data.getLastRow() < 2 || data.getLastColumn() < 2) {
      safeToast_(ss, "DATA sayfasında arşivlenecek işlem bulunmuyor.", CONFIG.MENU_NAME, 4, e);
      return;
    }

    // ANA_SAYFA üzerindeki aktif fon kodlarını oku (eski I sütunu tasfiye kontrolü için)
    var aktifAnaFonlar = {};
    if (ana && ana.getLastColumn() >= 2) {
      var ustBasliklar = ana.getRange(1, 2, 1, ana.getLastColumn() - 1).getValues()[0];
      for (var c = 0; c < ustBasliklar.length; c++) {
        var kodBaslik = String(ustBasliklar[c] || "").toUpperCase().trim();
        if (kodBaslik) aktifAnaFonlar[kodBaslik] = true;
      }
    }

    var numRows = data.getLastRow() - 1;
    var numCols = data.getLastColumn();
    var rows = data.getRange(2, 1, numRows, numCols).getValues();

    var bakiye = {};
    var manuelTasfiyeVar = {};
    var tasfiyeBittiIsaretli = {};
    var miktarliTasfiyeFonlar = {};

    for (var i = 0; i < rows.length; i++) {
      var fon = String(rows[i][1] || "").toUpperCase().trim();
      var tur = normalizeIslemTuru(rows[i][2]);
      if (!fon && tur === "BOS") continue;

      if (tur === "BILINMEYEN") {
        safeToast_(
          ss,
          "Satır " + (i + 2) + " içinde tanınmayan işlem türü ('" + rows[i][2] + "') var. Güvenlik için işlem durduruldu.",
          CONFIG.MENU_NAME,
          8,
          e
        );
        return;
      }

      if (!fon) continue;

      var adet = safeParseFloat(rows[i][3]);
      var tutar = rows[i].length > 5 ? safeParseFloat(rows[i][5]) : 0;
      var manuel = rows[i].length >= 9 ? safeParseFloat(rows[i][8]) : 0;

      if (tur === "ALIS" || tur === "BEDELSIZ") {
        bakiye[fon] = (bakiye[fon] || 0) + adet;
      } else if (tur === "TEMETTU") {
        if (adet > 0 && tutar === 0) {
          bakiye[fon] = (bakiye[fon] || 0) + adet;
        }
      } else if (tur === "SATIS") {
        bakiye[fon] = (bakiye[fon] || 0) - adet;
      } else if (tur === "TASFIYE") {
        if (adet > 0) {
          // Kısmi tasfiye koruması: adet belirtilmişse yalnızca bakiyeden düşülür, koşulsuz kapatılmaz
          bakiye[fon] = (bakiye[fon] || 0) - adet;
          miktarliTasfiyeFonlar[fon] = true;
        } else {
          // adet <= 0 veya boş ise tam tasfiye kabul edilir
          tasfiyeBittiIsaretli[fon] = true;
        }
      } else if (tur === "BOS") {
        if (manuel > 0) {
          manuelTasfiyeVar[fon] = true;
        } else if (Math.abs(adet) > 0 || Math.abs(tutar) > 0) {
          safeToast_(
            ss,
            "Satır " + (i + 2) + " içinde '" + fon + "' için işlem türü boş bırakılmış ancak adet/tutar girilmiş. Güvenlik için arşivleme durduruldu.",
            CONFIG.MENU_NAME,
            8,
            e
          );
          return;
        }
      }
    }

    var fonHavuzu = {};
    Object.keys(bakiye).forEach(function(k) { fonHavuzu[k] = true; });
    Object.keys(manuelTasfiyeVar).forEach(function(k) { fonHavuzu[k] = true; });
    Object.keys(tasfiyeBittiIsaretli).forEach(function(k) { fonHavuzu[k] = true; });

    var bitenSet = {};
    var kismiTasfiyeBekleyen = [];
    var tumFonlar = Object.keys(fonHavuzu);

    for (var fIdx = 0; fIdx < tumFonlar.length; fIdx++) {
      var f = tumFonlar[fIdx];
      var normalBitti = (f in bakiye) && Math.abs(bakiye[f]) < 0.0001;
      var tamTasfiyeBitti = Boolean(tasfiyeBittiIsaretli[f]);
      var manuelTasfiyeTamam = Boolean(manuelTasfiyeVar[f]) && !aktifAnaFonlar[f];

      if (normalBitti || tamTasfiyeBitti || manuelTasfiyeTamam) {
        bitenSet[f] = true;
      } else if (miktarliTasfiyeFonlar[f]) {
        kismiTasfiyeBekleyen.push(f);
      }
    }

    if (kismiTasfiyeBekleyen.length > 0) {
      LOG.info("Kısmi tasfiye korumasıyla arşiv dışı tutulan fonlar: " + kismiTasfiyeBekleyen.join(", "));
    }

    var movePayload = [];
    var rowsToDelete = [];

    for (var j = 0; j < rows.length; j++) {
      var fonKodu = String(rows[j][1] || "").toUpperCase().trim();
      if (fonKodu && bitenSet[fonKodu]) {
        // Arşivlenen satırlarda kırık satır referansı oluşmaması için formül yerine hesaplanmış değer yazılır
        movePayload.push(rows[j].slice());
        rowsToDelete.push(j + 2);
      }
    }

    if (movePayload.length === 0) {
      var bosMesaj = kismiTasfiyeBekleyen.length > 0
        ? "Arşivlenecek tamamlanmış fon yok. Kalan bakiyeli kısmi tasfiye korundu: " + kismiTasfiyeBekleyen.join(", ")
        : "Arşivlenecek tamamlanmış fon işlemi bulunamadı.";
      safeToast_(ss, bosMesaj, CONFIG.MENU_NAME, 5, e);
      return;
    }

    // 1. Önce BITEN_ISLEMLER sayfasına değer olarak yaz ve yazımı doğrula
    var hedefBaslangic = target.getLastRow() + 1;
    target.getRange(hedefBaslangic, 1, movePayload.length, numCols).setValues(movePayload);
    SpreadsheetApp.flush();

    if (target.getLastRow() < hedefBaslangic + movePayload.length - 1) {
      safeToast_(ss, "Hedef sayfaya yazma doğrulanamadı; DATA sayfasından hiçbir satır silinmedi.", CONFIG.MENU_NAME, 7, e);
      return;
    }

    // 2. Yalnızca taşınan satırları alttan üste tek tek sil (aktif satırların formülleri DATA içinde korunur)
    for (var d = rowsToDelete.length - 1; d >= 0; d--) {
      data.deleteRow(rowsToDelete[d]);
    }

    LOG.info(movePayload.length + " satır işlem değer olarak arşivlendi.");
    safeToast_(ss, movePayload.length + " satır tamamlanmış işlem arşivlendi.", CONFIG.MENU_NAME, 4, e);
  } catch (err) {
    LOG.error("bitenleriArsivle hatası: " + err.message);
    safeToast_(ss, "Arşivleme hatası: " + err.message, CONFIG.MENU_NAME, 6, e);
  } finally {
    lock.releaseLock();
  }
}

function aylikPerformansKaydet(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    safeToast_(ss, "Sistem şu an meşgul, lütfen tekrar deneyin.", CONFIG.MENU_NAME, 4, e);
    return;
  }

  try {
    var ana = ss.getSheetByName(CONFIG.SHEETS.MAIN) || ss.getSheets()[0];
    var arsiv = ss.getSheetByName(CONFIG.SHEETS.ARCHIVE);
    var xirr = ss.getSheetByName(CONFIG.SHEETS.XIRR);

    if (!ana || !arsiv || !xirr) {
      safeToast_(ss, "ANA_SAYFA, ARSIV veya XIRR_LOG sekmesi bulunamadı!", CONFIG.MENU_NAME, 5, e);
      return;
    }

    var safRaw = ana.getRange(CONFIG.CELLS.PURE_RETURN).getValue();
    var brutRaw = xirr.getRange(CONFIG.CELLS.XIRR_GROSS).getValue();
    var netRaw = xirr.getRange(CONFIG.CELLS.XIRR_NET).getValue();

    var saf = parseValidMetric_(safRaw);
    var brut = parseValidMetric_(brutRaw);
    var net = parseValidMetric_(netRaw);

    var hataliHucreler = [];
    if (saf === null) hataliHucreler.push(ana.getName() + "!" + CONFIG.CELLS.PURE_RETURN + " ('" + safRaw + "')");
    if (brut === null) hataliHucreler.push(xirr.getName() + "!" + CONFIG.CELLS.XIRR_GROSS + " ('" + brutRaw + "')");
    if (net === null) hataliHucreler.push(xirr.getName() + "!" + CONFIG.CELLS.XIRR_NET + " ('" + netRaw + "')");

    if (hataliHucreler.length > 0) {
      var hataMesaji = "Mühürleme iptal: Geçersiz/boş performans verisi -> " + hataliHucreler.join(", ");
      LOG.error(hataMesaji);
      safeToast_(ss, hataMesaji, CONFIG.MENU_NAME, 8, e);
      return;
    }

    if (Math.abs(saf) > 5 || Math.abs(brut) > 5 || Math.abs(net) > 5) {
      LOG.warn("Yüksek oran uyarısı (birim kontrolü önerilir): saf=" + saf + ", brut=" + brut + ", net=" + net);
    }

    var simdi = new Date();
    var tz = CONFIG.TIMEZONE || "GMT+3";
    var ayIdx = Number(Utilities.formatDate(simdi, tz, "M")) - 1;
    var yilStr = Utilities.formatDate(simdi, tz, "yyyy");
    var ay = AYLAR_TR[ayIdx] + " " + yilStr;

    var maxRow = Math.max(arsiv.getLastRow(), 2);
    var jDegerler = arsiv.getRange(2, 10, maxRow - 1, 1).getValues();
    var hedefSatir = -1;
    var ilkBosSatir = -1;

    for (var i = 0; i < jDegerler.length; i++) {
      var mevcut = String(jDegerler[i][0] || "").trim();
      if (!mevcut && ilkBosSatir === -1) {
        ilkBosSatir = i + 2;
      }
      if (mevcut.toLocaleLowerCase("tr-TR") === ay.toLocaleLowerCase("tr-TR")) {
        hedefSatir = i + 2;
        break;
      }
    }

    if (hedefSatir === -1) {
      hedefSatir = (ilkBosSatir !== -1) ? ilkBosSatir : (maxRow + 1);
    }

    arsiv.getRange(hedefSatir, 10, 1, 4).setValues([[ay, saf, brut, net]]);
    arsiv.getRange(hedefSatir, 11, 1, 3).setNumberFormat("0.00%");

    LOG.info(ay + " performans mühürlendi (satır " + hedefSatir + ").");
    safeToast_(ss, ay + " performansı arşive mühürlendi.", CONFIG.MENU_NAME, 3, e);
  } catch (err) {
    LOG.error("aylikPerformansKaydet hatası: " + err.message);
    safeToast_(ss, "Aylık mühürleme hatası: " + err.message, CONFIG.MENU_NAME, 5, e);
  } finally {
    lock.releaseLock();
  }
}

function otomatikYenile(e) {
  if (e) {
    var saat = Number(Utilities.formatDate(new Date(), CONFIG.TIMEZONE || "GMT+3", "H"));
    if (saat >= CONFIG.SLEEP_START_HOUR && saat < CONFIG.SLEEP_END_HOUR) {
      LOG.debug("Uyku saati, otomatik yenileme pas geçildi.");
      return;
    }
  }

  var ss = SpreadsheetApp.getActiveSpreadsheet();

  if (!e && isPlaceholderApiUrl_(CONFIG.API_URL)) {
    safeToast_(
      ss,
      "CONFIG.API_URL henüz yapılandırılmamış. Apps Script editöründe kendi Render adresinizi girip kaydedin.",
      CONFIG.MENU_NAME,
      7
    );
    return;
  }

  try {
    var hedefAd = CONFIG.SHEETS.MAIN ? String(CONFIG.SHEETS.MAIN).trim() : "";
    var sheet = hedefAd !== "" ? ss.getSheetByName(hedefAd) : ss.getSheets()[0];
    if (!sheet) sheet = ss.getSheets()[0];

    var damga = new Date().toISOString();
    sheet.getRange(CONFIG.REFRESH_CELL).setValue(e ? damga : ("FORCE_" + damga));

    LOG.info("Sayfa yenileme tetiklendi.");
    safeToast_(ss, "Canlı fiyat yenileme tetiklendi (" + sheet.getName() + "!" + CONFIG.REFRESH_CELL + ").", CONFIG.MENU_NAME, 3, e);
  } catch (err) {
    LOG.error("otomatikYenile hatası: " + err.message);
    safeToast_(ss, "Yenileme hatası: " + err.message, CONFIG.MENU_NAME, 5, e);
  }
}

/* ============================================================
9. API UYANDIRMA (AKILLI KEEP-ALIVE & SAĞLIK RAPORU)
   ============================================================ */
function apiUyandir(e) {
  if (e) {
    var saat = Number(Utilities.formatDate(new Date(), CONFIG.TIMEZONE || "GMT+3", "H"));
    if (saat >= CONFIG.SLEEP_START_HOUR && saat < CONFIG.SLEEP_END_HOUR) {
      LOG.debug("Uyku saati, API uyandırma pas geçildi.");
      return;
    }
  }

  var ss = SpreadsheetApp.getActiveSpreadsheet();

  if (isPlaceholderApiUrl_(CONFIG.API_URL)) {
    LOG.warn("apiUyandir iptal: CONFIG.API_URL varsayılan/boş.");
    safeToast_(
      ss,
      "CONFIG.API_URL henüz yapılandırılmamış. Apps Script editöründe kendi Render adresinizi girip kaydedin.",
      CONFIG.MENU_NAME,
      7,
      e
    );
    return;
  }

  try {
    var healthUrl = CONFIG.API_URL.replace(/\/+$/, "") + "/health";
    var res = UrlFetchApp.fetch(healthUrl, {
      muteHttpExceptions: true,
      headers: getAuthHeaders()
    });
    LOG.debug("API uyanık tutma sinyali gönderildi.");

    if (!e) {
      var kod = res.getResponseCode();
      var mesaj = "";

      if (kod === 200) {
        mesaj = "Sunucu aktif (HTTP 200).";
        try {
          var saglik = JSON.parse(res.getContentText() || "{}");
          var ekBilgiler = [];

          if (saglik && saglik.last_live_fetch_ts) {
            var rawTs = saglik.last_live_fetch_ts;
            var tsMs = 0;
            if (typeof rawTs === "number" && isFinite(rawTs)) {
              tsMs = rawTs < 1e12 ? rawTs * 1000 : rawTs;
            } else if (typeof rawTs === "string") {
              var sayiTs = Number(rawTs);
              if (!isNaN(sayiTs) && sayiTs > 0) {
                tsMs = sayiTs < 1e12 ? sayiTs * 1000 : sayiTs;
              } else {
                var parsedDate = new Date(rawTs);
                if (!isNaN(parsedDate.getTime())) tsMs = parsedDate.getTime();
              }
            }
            if (tsMs > 0) {
              ekBilgiler.push("Son canlı çekim: " + formatEpochTr_(tsMs));
            }
          }

          if (saglik && saglik.force_cooldown_sec !== undefined && saglik.force_cooldown_sec !== null) {
            ekBilgiler.push("Force bekleme: " + saglik.force_cooldown_sec + " sn");
          }

          if (ekBilgiler.length > 0) {
            mesaj += " " + ekBilgiler.join(" | ");
          }
        } catch (parseErr) {
          // JSON dışı düz metin /health yanıtları için varsayılan mesaj korunur
        }
      } else if (kod === 403) {
        mesaj = "API anahtarı reddedildi (HTTP 403). Script Properties 'API_KEY' değerini kontrol edin.";
      } else if (kod === 502 || kod === 503 || kod === 504) {
        mesaj = "Sunucu uyanıyor olabilir (HTTP " + kod + "). 15-30 sn sonra tekrar deneyin.";
      } else {
        mesaj = "Sunucu yanıt kodu: " + kod;
      }

      safeToast_(ss, mesaj, CONFIG.MENU_NAME, 6, e);
    }
  } catch (err) {
    LOG.warn("API Uyandırma sinyali uyarısı: " + err.message);
    safeToast_(
      ss,
      "Sunucuya ulaşılamadı (" + err.message + "). Render servisinin açık ve CONFIG.API_URL adresinin doğru olduğundan emin olun.",
      CONFIG.MENU_NAME,
      7,
      e
    );
  }
}

/* ============================================================
10. DATA SAYFASI VERİ DOĞRULAMA KURULUMU (ESNETİLMİŞ, DİNAMİK & E SÜTUNU SERBEST)
   ============================================================ */
function dataDogrulamaKur(e) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  try {
    var data = ss.getSheetByName(CONFIG.SHEETS.DATA);
    if (!data) {
      safeToast_(ss, "'" + CONFIG.SHEETS.DATA + "' sekmesi bulunamadı!", CONFIG.MENU_NAME, 5, e);
      return;
    }

    var maxRows = data.getMaxRows();
    if (maxRows < 2) {
      safeToast_(ss, "DATA sayfasında veri doğrulama uygulanacak satır (2. satır ve sonrası) bulunamadı.", CONFIG.MENU_NAME, 5, e);
      return;
    }

    var rowCount = maxRows - 1;

    // Önce eski kuralları tamamen temizle (E sütunu dahil)
    data.getRange(2, 1, rowCount, 1).clearDataValidations();
    data.getRange(2, 3, rowCount, 1).clearDataValidations();
    data.getRange(2, 4, rowCount, 2).clearDataValidations();

    // Esnetilmiş kurallar (setAllowInvalid(true) -> uyarı verir, engellemez)
    var tarihKurali = SpreadsheetApp.newDataValidation()
      .requireDate()
      .setAllowInvalid(true)
      .setHelpText("Geçerli bir tarih girin (Örn: GG.AA.YYYY).")
      .build();

    var turKurali = SpreadsheetApp.newDataValidation()
      .requireValueInList(IZINLI_ISLEM_TURLERI, true)
      .setAllowInvalid(true)
      .setHelpText("İzin verilen türlerden birini seçin: " + IZINLI_ISLEM_TURLERI.join(", ") + ".")
      .build();

    var adetKurali = SpreadsheetApp.newDataValidation()
      .requireNumberGreaterThanOrEqualTo(0)
      .setAllowInvalid(true)
      .setHelpText("Adet değeri 0 veya pozitif bir sayı olmalıdır.")
      .build();

    data.getRange(2, 1, rowCount, 1).setDataValidation(tarihKurali);
    data.getRange(2, 4, rowCount, 1).setDataValidation(adetKurali);

    // C sütunu açılır listesini SADECE B sütununda fon kodu olan satırlara koy
    var bValues = data.getRange(2, 2, rowCount, 1).getValues();
    for (var i = 0; i < bValues.length; i++) {
      if (String(bValues[i][0] || "").trim() !== "") {
        data.getRange(i + 2, 3).setDataValidation(turKurali);
      }
    }

    LOG.info("DATA doğrulama kuralları uygulandı (E sütunu hariç, C sütunu dinamik).");
    safeToast_(
      ss,
      "DATA kuralları güncellendi: E sütunu temizlendi, C açılır listesi sadece dolu satırlarda aktif.",
      CONFIG.MENU_NAME,
      6,
      e
    );
  } catch (err) {
    LOG.error("dataDogrulamaKur hatası: " + err.message);
    safeToast_(ss, "Veri doğrulama kurulum hatası: " + err.message, CONFIG.MENU_NAME, 6, e);
  }
}

/* ============================================================
11. OPSİYONEL GOOGLE DRIVE YEDEKLEME MODÜLÜ BİLGİLENDİRMESİ
   ============================================================
   Not: Bu ana betikte en az yetki ilkesi gereği DriveApp kullanılmamıştır.
   Otomatik Google Drive yedeklemesi kullanmak isterseniz, GitHub deposundaki
   'opsiyonel_drive_yedek.gs' dosyasını bu Apps Script projesine ayrı bir
   komut dosyası olarak ekleyebilirsiniz. Modül eklendiğinde menüdeki
   '💾 Drive Yedeği Al' seçeneği otomatik olarak aktifleşir.
   ============================================================ */
