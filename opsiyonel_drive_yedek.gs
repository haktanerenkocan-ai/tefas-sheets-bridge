/**
 * İSTEĞE BAĞLI MODÜL: Haftalık Otomatik Google Drive Yedekleme (v7.1.3)
 * Ana betikteki CONFIG.BACKUP_FOLDER_NAME, CONFIG.BACKUP_RETENTION_DAYS,
 * CONFIG.TIMEZONE ve CONFIG.MENU_NAME ayarlarını okur; tanımlı değilse
 * varsayılan değerleri kullanır.
 * Yalnızca bu dosya projeye eklendiğinde Google Drive izni istenir.
 */
function otomatikYedekAlVeTemizle(e) {
  function logYaz_(seviye, mesaj) {
    if (typeof LOG !== "undefined" && LOG && typeof LOG[seviye] === "function") {
      LOG[seviye](mesaj);
    } else {
      Logger.log("[" + seviye.toUpperCase() + "] " + mesaj);
    }
  }

  var ss = SpreadsheetApp.getActiveSpreadsheet();
  if (!ss) {
    logYaz_("error", "Drive yedekleme iptal: Aktif e-tablo bulunamadı.");
    return;
  }

  var hasConfig = (typeof CONFIG !== "undefined" && CONFIG);

  var klasorAdi = (hasConfig && CONFIG.BACKUP_FOLDER_NAME && String(CONFIG.BACKUP_FOLDER_NAME).trim() !== "")
    ? String(CONFIG.BACKUP_FOLDER_NAME).trim()
    : "PYS Yedek Arşivi";

  var rawGun = hasConfig ? Number(CONFIG.BACKUP_RETENTION_DAYS) : NaN;
  var saklamaGunu = (isFinite(rawGun) && rawGun > 0) ? rawGun : 7;

  var tz = (hasConfig && CONFIG.TIMEZONE && String(CONFIG.TIMEZONE).trim() !== "")
    ? String(CONFIG.TIMEZONE).trim()
    : (Session.getScriptTimeZone() || "GMT+3");

  var menuAdi = (hasConfig && CONFIG.MENU_NAME && String(CONFIG.MENU_NAME).trim() !== "")
    ? String(CONFIG.MENU_NAME).trim()
    : "Drive Yedeği";

  function bildir_(mesaj, sure) {
    if (typeof safeToast_ === "function") {
      safeToast_(ss, mesaj, menuAdi, sure || 5, e);
    } else if (!e) {
      try {
        ss.toast(mesaj, menuAdi, sure || 5);
      } catch (ignore) {}
    }
  }

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    logYaz_("warn", "Drive yedekleme atlandı: Kilit alınamadı.");
    bildir_("Yedekleme şu an meşgul, birkaç saniye sonra tekrar deneyin.", 4);
    return;
  }

  try {
    var klasorler = DriveApp.getFoldersByName(klasorAdi);
    var klasor = null;
    while (klasorler.hasNext()) {
      var aday = klasorler.next();
      if (!aday.isTrashed()) {
        klasor = aday;
        break;
      }
    }
    if (!klasor) {
      klasor = DriveApp.createFolder(klasorAdi);
    }

    SpreadsheetApp.flush();

    var tabloAdi = ss.getName();
    var yedekOneki = tabloAdi + " - Yedek (";
    var tarihStr = Utilities.formatDate(new Date(), tz, "yyyy-MM-dd_HH-mm");
    var yedekAdi = yedekOneki + tarihStr + ")";

    var dosya = DriveApp.getFileById(ss.getId());
    dosya.makeCopy(yedekAdi, klasor);

    // Saklama süresinden eski (yalnızca bu tabloya ait) yedek kopyalarını temizle
    var sinirMs = Date.now() - (saklamaGunu * 24 * 60 * 60 * 1000);
    var mevcutDosyalar = klasor.getFiles();
    var silinenSayisi = 0;

    while (mevcutDosyalar.hasNext()) {
      var f = mevcutDosyalar.next();
      if (!f.isTrashed() && f.getName().indexOf(yedekOneki) === 0 && f.getDateCreated().getTime() < sinirMs) {
        f.setTrashed(true);
        silinenSayisi++;
      }
    }

    var ozet = "Yedek '" + klasorAdi + "' klasörüne kaydedildi (" + saklamaGunu + " gün saklama"
      + (silinenSayisi > 0 ? ", " + silinenSayisi + " eski yedek temizlendi" : "") + ").";
    logYaz_("info", ozet + " Dosya: " + yedekAdi);
    bildir_(ozet, 5);
  } catch (err) {
    logYaz_("error", "Drive yedekleme hatası: " + err.message);
    bildir_("Drive yedekleme hatası: " + err.message, 6);
  } finally {
    lock.releaseLock();
  }
}
