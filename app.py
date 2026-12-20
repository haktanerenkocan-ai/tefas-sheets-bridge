# ============================================================
# TEFAS Sheets Bridge (v7.1.4)
# Copyright (C) 2026 Haktan Eren Koçan (haktanerenkocan@gmail.com)
# Lisans: GNU Affero General Public License v3.0 (AGPL-3.0)
# ============================================================

import os
import gc
import hmac
import math
import re
import time
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote
from flask import Flask, request, jsonify, render_template_string
from pytefas import Crawler

app = Flask(__name__)
tefas_crawler = Crawler()

# ============================================================
# ORTAM DEĞİŞKENLERİ & YAPILANDIRMA
# ============================================================
APP_VERSION = "v7.1.4"
APP_TITLE = os.environ.get("APP_TITLE", "TEFAS SHEETS BRIDGE")
APP_SUBTITLE = os.environ.get("APP_SUBTITLE", "Açık Kaynak TEFAS Veri Köprüsü & Canlı İzleme Paneli")
DEFAULT_FUNDS_RAW = os.environ.get("DEFAULT_FUNDS", "AFT,GUH,KZL,GTL,AK3")
DEFAULT_FUNDS = [k.strip().upper() for k in DEFAULT_FUNDS_RAW.split(",") if k.strip()]
CACHE_SURESI = int(os.environ.get("CACHE_TTL_SEC", 900))                  # Varsayılan: 15 dakika (900 sn)
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "").strip()                   # Doldurulursa tüm veri/yönetim uç noktaları kilitlenir (panel HTML açıktır)
MAX_FUNDS_PER_REQUEST = int(os.environ.get("MAX_FUNDS_PER_REQUEST", 50))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", 60))
UNAUTH_RATE_LIMIT_PER_MIN = int(os.environ.get("UNAUTH_RATE_LIMIT_PER_MIN", 20))
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", 15))
FETCH_LOCK_WAIT_SEC = float(os.environ.get("FETCH_LOCK_WAIT_SEC", 10))
TEFAS_RATE_LIMIT_COOLDOWN_SEC = int(os.environ.get("TEFAS_RATE_LIMIT_COOLDOWN_SEC", 60))
FORCE_COOLDOWN_SEC = max(0, int(os.environ.get("FORCE_COOLDOWN_SEC", 45))) # Zorla yenileme (force=1) bekleme süresi (sn); 0 = kapalı

# Türkiye Saat Dilimi (GMT+3)
TR_TZ = timezone(timedelta(hours=3))
BASLANGIC_ZAMANI = time.time()

# Eşzamanlı Erişim Kilitleri
# Kilit sırası kuralı: STATE_LOCK yalnızca kısa bellek içi okuma/yazma için tutulur;
# ağ isteği veya FETCH_LOCK beklemesi sırasında asla elde tutulmaz.
STATE_LOCK = threading.Lock()
FETCH_LOCK = threading.Lock()

# Fon Bazlı Akıllı Önbellek
FUND_CACHE = {}

# IP Bazlı İstek Sınırı Kuyrukları
RATE_LIMIT_BUCKETS = {}

# Son 12 İsteği Tutan Hafif Log Kuyruğu
ISLEM_LOGLARI = deque(maxlen=12)

# Son Başarılı Canlı TEFAS Çekim Zamanı (force=1 cooldown ve /health için)
LAST_LIVE_FETCH_TS = 0.0
LAST_LIVE_FETCH_STR = "-"

# TEFAS Sağlık Durumu & Hız Sınırı Bekleme Penceresi
TEFAS_COOLDOWN_UNTIL = 0.0
TEFAS_DURUM = {
    "aktif": None,
    "mesaj": "Henüz kontrol edilmedi",
    "son_kontrol": "-"
}


def _get_rate_limit_exc_types():
    found = []
    for mod_name in ("pytefas", "pytefas.exceptions"):
        try:
            mod = __import__(mod_name, fromlist=["TefasRateLimitError"])
            cls = getattr(mod, "TefasRateLimitError", None)
            if isinstance(cls, type) and issubclass(cls, BaseException) and cls not in found:
                found.append(cls)
        except Exception:
            pass
    return tuple(found)


RATE_LIMIT_EXC_TYPES = _get_rate_limit_exc_types()


def _is_rate_limit_error(exc):
    if RATE_LIMIT_EXC_TYPES and isinstance(exc, RATE_LIMIT_EXC_TYPES):
        return True
    name = type(exc).__name__.lower()
    if "ratelimit" in name:
        return True
    msg = str(exc).lower()
    return ("too many requests" in msg) or ("429" in msg and "rate" in msg)


def _extract_retry_after(exc, default=None):
    fallback = max(1, int(TEFAS_RATE_LIMIT_COOLDOWN_SEC if default is None else default))
    for attr in ("retry_after", "wait_seconds", "reset_after", "reset_in"):
        val = getattr(exc, attr, None)
        if isinstance(val, (int, float)) and math.isfinite(val) and val > 0:
            return max(1, int(math.ceil(val)))
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:s|sn|sec|secs|second|seconds|saniye)\b",
        str(exc),
        re.IGNORECASE,
    )
    if m:
        try:
            val = float(m.group(1))
            if 1 <= val <= 300:
                return int(math.ceil(val))
        except ValueError:
            pass
    return fallback


def _get_force_cooldown_remaining(simdi=None):
    # Bu yardımcı yalnızca STATE_LOCK tutulurken çağrılmalıdır.
    if FORCE_COOLDOWN_SEC <= 0 or LAST_LIVE_FETCH_TS <= 0:
        return 0
    t = time.time() if simdi is None else simdi
    kalan = (LAST_LIVE_FETCH_TS + FORCE_COOLDOWN_SEC) - t
    return max(0, int(math.ceil(kalan))) if kalan > 0 else 0


def simdi_str():
    return datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")


def get_ram_mb():
    try:
        with open("/proc/self/status", "r") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        pass
    return 0.0


def istemci_turu(req):
    ua = (req.headers.get("User-Agent") or "").lower()
    if "google-apps-script" in ua:
        return "Google Sheets"
    if req.args.get("kaynak") == "panel":
        return "Web Panel"
    return "Tarayıcı / Dış İstek"


def log_ekle(kaynak, endpoint, detay, sure_ms, durum):
    kayit = {
        "zaman": datetime.now(TR_TZ).strftime("%H:%M:%S"),
        "kaynak": kaynak,
        "endpoint": endpoint,
        "detay": detay,
        "sure_ms": round(sure_ms, 1),
        "durum": durum
    }
    with STATE_LOCK:
        ISLEM_LOGLARI.appendleft(kayit)


def get_client_ip(req):
    # Reverse proxy (Render / Cloudflare) arkasında istemci tarafından manipüle edilebilen
    # ilk X-Forwarded-For değeri yerine güvenilir son yönlendirici adresini kullanır.
    if req.access_route:
        return req.access_route[-1].strip()
    return req.remote_addr or "unknown"


def check_rate_limit(req):
    limit = RATE_LIMIT_PER_MIN if ADMIN_TOKEN else UNAUTH_RATE_LIMIT_PER_MIN
    if limit <= 0:
        return True

    ip = get_client_ip(req)
    simdi = time.time()
    pencere = 60.0

    with STATE_LOCK:
        if len(RATE_LIMIT_BUCKETS) > 500:
            silinecekler = [k for k, v in RATE_LIMIT_BUCKETS.items() if not v or (simdi - v[-1] > pencere)]
            for k in silinecekler:
                del RATE_LIMIT_BUCKETS[k]

        kuyruk = RATE_LIMIT_BUCKETS.get(ip)
        if kuyruk is None:
            kuyruk = deque()
            RATE_LIMIT_BUCKETS[ip] = kuyruk

        while kuyruk and (simdi - kuyruk[0] > pencere):
            kuyruk.popleft()

        if len(kuyruk) >= limit:
            return False

        kuyruk.append(simdi)
        return True


def is_authorized(req):
    if not ADMIN_TOKEN:
        return True

    # URL geçmişinde ve erişim loglarında anahtar sızıntısını önlemek için
    # yalnızca HTTP başlıkları ve POST JSON gövdesi kabul edilir.
    gelen = (
        req.headers.get("X-Api-Key")
        or req.headers.get("X-Admin-Token")
        or ""
    ).strip()

    if not gelen:
        auth_header = (req.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            gelen = auth_header[7:].strip()

    if not gelen and req.is_json:
        data = req.get_json(silent=True)
        if isinstance(data, dict):
            gelen = str(data.get("token") or data.get("api_key") or "").strip()

    if not gelen:
        return False

    admin_bytes = ADMIN_TOKEN.encode("utf-8")
    if hmac.compare_digest(gelen.encode("utf-8"), admin_bytes):
        return True

    try:
        return hmac.compare_digest(unquote(gelen).encode("utf-8"), admin_bytes)
    except Exception:
        return False


def _fill_from_cache(kodlar, simdi, sonuclar_fiyat, sonuclar_degisim, detaylar):
    # Bu yardımcı yalnızca STATE_LOCK tutulurken çağrılmalıdır.
    eksik = []
    for kod in kodlar:
        kayit = FUND_CACHE.get(kod)
        if kayit and (simdi - kayit["ts"] < CACHE_SURESI):
            kalan = int(CACHE_SURESI - (simdi - kayit["ts"]))
            sonuclar_fiyat[kod] = kayit["fiyat"]
            sonuclar_degisim[kod] = kayit["degisim"]
            detaylar[kod] = {
                "fiyat": kayit["fiyat"],
                "degisim": kayit["degisim"],
                "durum": "OK",
                "kaynak": "CACHE",
                "kalan_sn": kalan,
                "cekim_zamani": kayit["cekim_zamani"],
                "bulten_tarihi": kayit["bulten_tarihi"]
            }
        else:
            eksik.append(kod)
    return eksik


def _mark_error_entries(kodlar, sonuclar_fiyat, sonuclar_degisim, detaylar, zaman_etiketi):
    for kod in kodlar:
        sonuclar_fiyat[kod] = "HATA"
        sonuclar_degisim[kod] = "HATA"
        detaylar[kod] = {
            "fiyat": None,
            "degisim": None,
            "durum": "TEFAS_HATA",
            "kaynak": "HATA",
            "kalan_sn": 0,
            "cekim_zamani": zaman_etiketi,
            "bulten_tarihi": "-"
        }


def _error_503_response(hata_bilgisi=None):
    if hata_bilgisi:
        retry_after = max(1, int(hata_bilgisi.get("retry_after", 5)))
        mesaj = hata_bilgisi.get("mesaj") or "TEFAS servisine şu an ulaşılamıyor."
        resp = jsonify({"error": mesaj, "retry_after": retry_after})
        resp.headers["Retry-After"] = str(retry_after)
        return resp, 503
    return jsonify({"error": "TEFAS servisine şu an ulaşılamıyor."}), 503


def get_pytefas_data(kodlar, force_refresh=False):
    global TEFAS_DURUM, TEFAS_COOLDOWN_UNTIL, LAST_LIVE_FETCH_TS, LAST_LIVE_FETCH_STR
    simdi = time.time()
    zaman_etiketi = simdi_str()

    sonuclar_fiyat = {}
    sonuclar_degisim = {}
    detaylar = {}

    effective_force = force_refresh
    force_cooldown_kalan = 0
    if force_refresh:
        with STATE_LOCK:
            cd_kalan = _get_force_cooldown_remaining(simdi)
        if cd_kalan > 0:
            effective_force = False
            force_cooldown_kalan = cd_kalan

    if not effective_force:
        with STATE_LOCK:
            eksik_kodlar = _fill_from_cache(kodlar, simdi, sonuclar_fiyat, sonuclar_degisim, detaylar)
    else:
        eksik_kodlar = list(kodlar)

    if not eksik_kodlar:
        meta = {"force_cooldown_kalan": force_cooldown_kalan}
        return sonuclar_fiyat, sonuclar_degisim, detaylar, False, None, meta

    # TEFAS hız sınırı bekleme penceresindeyse kilidi ve dış isteği pas geçip hızlı dön
    with STATE_LOCK:
        cooldown_kalan = int(math.ceil(TEFAS_COOLDOWN_UNTIL - time.time()))
    if cooldown_kalan > 0:
        _mark_error_entries(eksik_kodlar, sonuclar_fiyat, sonuclar_degisim, detaylar, zaman_etiketi)
        herhangi_ok = any(d.get("durum") == "OK" for d in detaylar.values())
        hata_bilgisi = {
            "retry_after": cooldown_kalan,
            "mesaj": f"TEFAS hız sınırına takıldı. Lütfen {cooldown_kalan} saniye bekleyip tekrar deneyin."
        }
        meta = {"force_cooldown_kalan": force_cooldown_kalan}
        return sonuclar_fiyat, sonuclar_degisim, detaylar, (not herhangi_ok), hata_bilgisi, meta

    # Aynı anda yalnızca tek thread TEFAS çekimi yapar (single-flight)
    acquired = FETCH_LOCK.acquire(timeout=max(0.5, FETCH_LOCK_WAIT_SEC))
    if not acquired:
        _mark_error_entries(eksik_kodlar, sonuclar_fiyat, sonuclar_degisim, detaylar, zaman_etiketi)
        herhangi_ok = any(d.get("durum") == "OK" for d in detaylar.values())
        hata_bilgisi = {
            "retry_after": 5,
            "mesaj": "TEFAS sorgusu şu an devam ediyor. Lütfen birkaç saniye sonra tekrar deneyin."
        }
        meta = {"force_cooldown_kalan": force_cooldown_kalan}
        return sonuclar_fiyat, sonuclar_degisim, detaylar, (not herhangi_ok), hata_bilgisi, meta

    try:
        simdi = time.time()
        zaman_etiketi = simdi_str()

        # Beklerken önceki thread canlı çekim yapmış olabilir (force=1 spam koruması)
        if effective_force:
            with STATE_LOCK:
                cd_kalan = _get_force_cooldown_remaining(simdi)
            if cd_kalan > 0:
                effective_force = False
                force_cooldown_kalan = cd_kalan

        # Beklerken önceki thread önbelleği doldurmuş olabilir
        if not effective_force:
            with STATE_LOCK:
                eksik_kodlar = _fill_from_cache(eksik_kodlar, simdi, sonuclar_fiyat, sonuclar_degisim, detaylar)
            if not eksik_kodlar:
                meta = {"force_cooldown_kalan": force_cooldown_kalan}
                return sonuclar_fiyat, sonuclar_degisim, detaylar, False, None, meta

        # Beklerken önceki thread hız sınırına takılmış olabilir
        with STATE_LOCK:
            cooldown_kalan = int(math.ceil(TEFAS_COOLDOWN_UNTIL - time.time()))
        if cooldown_kalan > 0:
            _mark_error_entries(eksik_kodlar, sonuclar_fiyat, sonuclar_degisim, detaylar, zaman_etiketi)
            herhangi_ok = any(d.get("durum") == "OK" for d in detaylar.values())
            hata_bilgisi = {
                "retry_after": cooldown_kalan,
                "mesaj": f"TEFAS hız sınırına takıldı. Lütfen {cooldown_kalan} saniye bekleyip tekrar deneyin."
            }
            meta = {"force_cooldown_kalan": force_cooldown_kalan}
            return sonuclar_fiyat, sonuclar_degisim, detaylar, (not herhangi_ok), hata_bilgisi, meta

        bugun = datetime.now(TR_TZ)
        baslangic = (bugun - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
        bitis = bugun.strftime("%Y-%m-%d")

        kalan_kodlar = set(eksik_kodlar)
        basarisiz_turler = []
        bos_turler = []
        herhangi_dolu_tablo = False
        rate_limited_retry = 0

        for fon_turu in ("YAT", "EMK", "BYF"):
            if not kalan_kodlar:
                break
            try:
                df = tefas_crawler.fetch(start=baslangic, end=bitis, kind=fon_turu)
                if df is None:
                    basarisiz_turler.append(fon_turu)
                    continue
                if df.empty:
                    bos_turler.append(fon_turu)
                    continue

                herhangi_dolu_tablo = True
                df = df.sort_values(by="date", ascending=True)
                kayit_ts = time.time()
                kayit_zamani = simdi_str()

                yeni_cache = {}
                bulunanlar = set()
                for kod in list(kalan_kodlar):
                    fon_df = df[df["fund_code"] == kod]
                    if not fon_df.empty:
                        son_satir = fon_df.iloc[-1]
                        ham_fiyat = son_satir["price"]
                        if ham_fiyat is None:
                            continue
                        try:
                            son_fiyat = float(ham_fiyat)
                        except (TypeError, ValueError):
                            continue
                        if not math.isfinite(son_fiyat) or son_fiyat <= 0:
                            continue

                        bulten_tarihi = str(son_satir["date"])[:10]
                        degisim = 0.0
                        if len(fon_df) >= 2:
                            ham_onceki = fon_df.iloc[-2]["price"]
                            try:
                                onceki_fiyat = float(ham_onceki)
                                if math.isfinite(onceki_fiyat) and onceki_fiyat > 0:
                                    degisim = (son_fiyat - onceki_fiyat) / onceki_fiyat
                            except (TypeError, ValueError):
                                pass

                        sonuclar_fiyat[kod] = son_fiyat
                        sonuclar_degisim[kod] = degisim

                        yeni_cache[kod] = {
                            "ts": kayit_ts,
                            "fiyat": son_fiyat,
                            "degisim": degisim,
                            "cekim_zamani": kayit_zamani,
                            "bulten_tarihi": bulten_tarihi
                        }

                        detaylar[kod] = {
                            "fiyat": son_fiyat,
                            "degisim": degisim,
                            "durum": "OK",
                            "kaynak": f"CANLI ({fon_turu})",
                            "kalan_sn": CACHE_SURESI,
                            "cekim_zamani": kayit_zamani,
                            "bulten_tarihi": bulten_tarihi
                        }
                        bulunanlar.add(kod)

                with STATE_LOCK:
                    if yeni_cache:
                        FUND_CACHE.update(yeni_cache)
                    LAST_LIVE_FETCH_TS = kayit_ts
                    LAST_LIVE_FETCH_STR = kayit_zamani

                kalan_kodlar -= bulunanlar
                del df
                gc.collect()
            except Exception as e:
                print(f"pytefas Hatası ({fon_turu}): {str(e)}")
                if _is_rate_limit_error(e):
                    rate_limited_retry = _extract_retry_after(e)
                    with STATE_LOCK:
                        TEFAS_COOLDOWN_UNTIL = max(TEFAS_COOLDOWN_UNTIL, time.time() + rate_limited_retry)
                    basarisiz_turler.append(fon_turu)
                    gc.collect()
                    break
                basarisiz_turler.append(fon_turu)
                gc.collect()

        # En az bir fon türü dolu geldiyse ve gerçek hata (exception/None) yoksa,
        # diğer türlerin boş DataFrame döndürmesi kesinti sayılmaz; kalan kodlar KOD YOK olur.
        # Tüm türler boş döndüyse sessiz kesinti kabul edilir.
        tum_bos = (not herhangi_dolu_tablo) and bool(bos_turler)
        if kalan_kodlar and (basarisiz_turler or tum_bos):
            hata_bilgisi = None
            if rate_limited_retry > 0:
                durum_mesaj = f"TEFAS hız sınırına takıldı. {rate_limited_retry} sn sonra tekrar deneyin."
                hata_bilgisi = {
                    "retry_after": rate_limited_retry,
                    "mesaj": f"TEFAS hız sınırına takıldı. Lütfen {rate_limited_retry} saniye bekleyip tekrar deneyin."
                }
            elif basarisiz_turler:
                hata_detay = ", ".join(basarisiz_turler)
                durum_mesaj = f"TEFAS kısmi/tam kesinti ({hata_detay} yanıt vermedi)."
            else:
                durum_mesaj = "TEFAS tüm fon türlerinde boş yanıt döndürdü."

            with STATE_LOCK:
                TEFAS_DURUM = {
                    "aktif": False,
                    "mesaj": durum_mesaj,
                    "son_kontrol": zaman_etiketi
                }
            _mark_error_entries(kalan_kodlar, sonuclar_fiyat, sonuclar_degisim, detaylar, zaman_etiketi)
            herhangi_ok = any(d.get("durum") == "OK" for d in detaylar.values())
            meta = {"force_cooldown_kalan": force_cooldown_kalan}
            return sonuclar_fiyat, sonuclar_degisim, detaylar, (not herhangi_ok), hata_bilgisi, meta

        with STATE_LOCK:
            TEFAS_DURUM = {
                "aktif": True,
                "mesaj": "TEFAS API aktif ve veri akışı sorunsuz.",
                "son_kontrol": zaman_etiketi
            }

        for kod in kalan_kodlar:
            sonuclar_fiyat[kod] = "KOD YOK"
            sonuclar_degisim[kod] = "KOD YOK"
            detaylar[kod] = {
                "fiyat": None,
                "degisim": None,
                "durum": "KOD_YOK",
                "kaynak": "BULUNAMADI",
                "kalan_sn": 0,
                "cekim_zamani": zaman_etiketi,
                "bulten_tarihi": "-"
            }

        meta = {"force_cooldown_kalan": force_cooldown_kalan}
        return sonuclar_fiyat, sonuclar_degisim, detaylar, False, None, meta
    finally:
        FETCH_LOCK.release()


def _kaynak_ozeti_hesapla(force, detaylar, cooldown_kalan):
    hepsi_cache = bool(detaylar) and all(d.get("kaynak") == "CACHE" for d in detaylar.values())
    if cooldown_kalan > 0 and hepsi_cache:
        return f"Cache (Force Bekleme {cooldown_kalan}s)", "cache-cooldown"
    if force and cooldown_kalan > 0:
        return f"Karma (Force Bekleme {cooldown_kalan}s)", "mixed-cooldown"
    if force:
        return "Zorla Canlı", "live"
    if hepsi_cache:
        return "Cache", "cache"
    return "TEFAS Canlı", "live"


# ============================================================
# SAĞLIK KONTROLÜ & GOOGLE SHEETS ENDPOINT'LERİ
# ============================================================
@app.route("/health")
def health_check():
    simdi = time.time()
    with STATE_LOCK:
        last_ts = LAST_LIVE_FETCH_TS
        last_str = LAST_LIVE_FETCH_STR
        force_kalan = _get_force_cooldown_remaining(simdi)
        tefas_cd_kalan = max(0, int(math.ceil(TEFAS_COOLDOWN_UNTIL - simdi)))
        tefas_aktif = TEFAS_DURUM["aktif"]

    return jsonify({
        "status": "ok",
        "version": APP_VERSION,
        "uptime_sn": int(simdi - BASLANGIC_ZAMANI),
        "auth_required": bool(ADMIN_TOKEN),
        "force_cooldown_sec": FORCE_COOLDOWN_SEC,
        "force_cooldown_kalan_sn": force_kalan,
        "tefas_cooldown_kalan_sn": tefas_cd_kalan,
        "last_live_fetch_ts": int(last_ts) if last_ts > 0 else None,
        "last_live_fetch": last_str if last_ts > 0 else None,
        "tefas_aktif": tefas_aktif
    })


@app.route("/toplu_fiyat")
def get_toplu_fiyat():
    if not check_rate_limit(request):
        return jsonify({"error": "Çok fazla istek gönderildi. Lütfen biraz bekleyin."}), 429
    if not is_authorized(request):
        log_ekle(istemci_turu(request), "/toplu_fiyat", "Yetkisiz İstek", 0.2, "Reddedildi (403)")
        return jsonify({"error": "Yetkisiz erişim. Geçerli API anahtarı (ADMIN_TOKEN) gerekli."}), 403

    t0 = time.time()
    kodlar_str = request.args.get("kodlar", "").upper()
    force = request.args.get("force", "0") == "1"
    if not kodlar_str:
        return jsonify({})

    kod_listesi = list(dict.fromkeys([k.strip() for k in kodlar_str.split(",") if k.strip()]))
    if not kod_listesi:
        return jsonify({})
    if len(kod_listesi) > MAX_FUNDS_PER_REQUEST:
        return jsonify({"error": f"Tek istekte en fazla {MAX_FUNDS_PER_REQUEST} fon kodu sorgulanabilir."}), 400

    fiyatlar, _, detaylar, tam_kesinti, hata_bilgisi, meta = get_pytefas_data(kod_listesi, force_refresh=force)
    sure_ms = (time.time() - t0) * 1000

    if tam_kesinti:
        log_detay = f"Bekleme ({hata_bilgisi['retry_after']}s)" if hata_bilgisi else "TEFAS Kesinti"
        log_ekle(istemci_turu(request), "/toplu_fiyat (" + ",".join(kod_listesi) + ")", log_detay, sure_ms, "Hata (503)")
        return _error_503_response(hata_bilgisi)

    cooldown_kalan = meta.get("force_cooldown_kalan", 0)
    kaynak_etiket, source_header = _kaynak_ozeti_hesapla(force, detaylar, cooldown_kalan)
    durum = "Başarılı" if any(isinstance(v, (int, float)) and v > 0 for v in fiyatlar.values()) else "Kod Yok"
    log_ekle(istemci_turu(request), "/toplu_fiyat (" + ",".join(kod_listesi) + ")", kaynak_etiket, sure_ms, durum)

    resp = jsonify(fiyatlar)
    resp.headers["X-Data-Source"] = source_header
    if cooldown_kalan > 0:
        resp.headers["X-Force-Cooldown-Remaining"] = str(cooldown_kalan)
    return resp


@app.route("/toplu_degisim")
def get_toplu_degisim():
    if not check_rate_limit(request):
        return jsonify({"error": "Çok fazla istek gönderildi. Lütfen biraz bekleyin."}), 429
    if not is_authorized(request):
        log_ekle(istemci_turu(request), "/toplu_degisim", "Yetkisiz İstek", 0.2, "Reddedildi (403)")
        return jsonify({"error": "Yetkisiz erişim. Geçerli API anahtarı (ADMIN_TOKEN) gerekli."}), 403

    t0 = time.time()
    kodlar_str = request.args.get("kodlar", "").upper()
    force = request.args.get("force", "0") == "1"
    if not kodlar_str:
        return jsonify({})

    kod_listesi = list(dict.fromkeys([k.strip() for k in kodlar_str.split(",") if k.strip()]))
    if not kod_listesi:
        return jsonify({})
    if len(kod_listesi) > MAX_FUNDS_PER_REQUEST:
        return jsonify({"error": f"Tek istekte en fazla {MAX_FUNDS_PER_REQUEST} fon kodu sorgulanabilir."}), 400

    _, degisimler, detaylar, tam_kesinti, hata_bilgisi, meta = get_pytefas_data(kod_listesi, force_refresh=force)
    sure_ms = (time.time() - t0) * 1000

    if tam_kesinti:
        log_detay = f"Bekleme ({hata_bilgisi['retry_after']}s)" if hata_bilgisi else "TEFAS Kesinti"
        log_ekle(istemci_turu(request), "/toplu_degisim (" + ",".join(kod_listesi) + ")", log_detay, sure_ms, "Hata (503)")
        return _error_503_response(hata_bilgisi)

    cooldown_kalan = meta.get("force_cooldown_kalan", 0)
    kaynak_etiket, source_header = _kaynak_ozeti_hesapla(force, detaylar, cooldown_kalan)
    durum = "Başarılı" if any(isinstance(v, (int, float)) for v in degisimler.values()) else "Kod Yok"
    log_ekle(istemci_turu(request), "/toplu_degisim (" + ",".join(kod_listesi) + ")", kaynak_etiket, sure_ms, durum)

    resp = jsonify(degisimler)
    resp.headers["X-Data-Source"] = source_header
    if cooldown_kalan > 0:
        resp.headers["X-Force-Cooldown-Remaining"] = str(cooldown_kalan)
    return resp


# ============================================================
# WEB KONTROL PANELİ API ENDPOINT'LERİ
# ============================================================
@app.route("/api/panel_test")
def api_panel_test():
    if not check_rate_limit(request):
        return jsonify({"error": "Çok fazla istek gönderildi."}), 429
    if not is_authorized(request):
        return jsonify({"error": "Yetkisiz erişim."}), 403

    t0 = time.time()
    kodlar_str = request.args.get("kodlar", "").upper()
    force = request.args.get("force", "0") == "1"
    if not kodlar_str:
        return jsonify({"sonuclar": {}, "sure_ms": 0})

    kod_listesi = list(dict.fromkeys([k.strip() for k in kodlar_str.split(",") if k.strip()]))
    if not kod_listesi:
        return jsonify({"sonuclar": {}, "sure_ms": 0})
    if len(kod_listesi) > MAX_FUNDS_PER_REQUEST:
        return jsonify({"error": f"Tek seferde en fazla {MAX_FUNDS_PER_REQUEST} fon kodu test edilebilir."}), 400

    _, _, detaylar, tam_kesinti, hata_bilgisi, meta = get_pytefas_data(kod_listesi, force_refresh=force)
    sure_ms = round((time.time() - t0) * 1000, 1)
    cooldown_kalan = meta.get("force_cooldown_kalan", 0)
    hepsi_cache = bool(detaylar) and all(d.get("kaynak") == "CACHE" for d in detaylar.values())

    if tam_kesinti:
        durum = f"Bekleme ({hata_bilgisi['retry_after']}s)" if hata_bilgisi else "TEFAS Yanıt Yok (503)"
    elif any(d.get("durum") == "OK" for d in detaylar.values()):
        durum = f"Cache (Bekleme {cooldown_kalan}s)" if (cooldown_kalan > 0 and hepsi_cache) else "Başarılı"
    else:
        durum = "Kod Bulunamadı"

    log_mod = (
        f"Zorla Bekleme ({cooldown_kalan}s)"
        if (force and cooldown_kalan > 0)
        else ("Zorla Yenile" if force else "Akıllı Sorgu")
    )
    log_ekle("Web Panel", "Test (" + ",".join(kod_listesi) + ")", log_mod, sure_ms, durum)
    with STATE_LOCK:
        tefas_durum_kopya = dict(TEFAS_DURUM)

    return jsonify({
        "sonuclar": detaylar,
        "sure_ms": sure_ms,
        "tefas_durum": tefas_durum_kopya,
        "tefas_hatasi": tam_kesinti,
        "retry_after": hata_bilgisi["retry_after"] if hata_bilgisi else 0,
        "hata_mesaj": hata_bilgisi["mesaj"] if hata_bilgisi else "",
        "force_cooldown_kalan": cooldown_kalan
    })


@app.route("/api/sistem_durumu")
def api_sistem_durumu():
    if not check_rate_limit(request):
        return jsonify({"error": "Çok fazla istek gönderildi."}), 429
    if not is_authorized(request):
        return jsonify({"error": "Yetkisiz erişim."}), 403

    simdi = time.time()
    with STATE_LOCK:
        silinecekler = [k for k, v in FUND_CACHE.items() if simdi - v["ts"] >= CACHE_SURESI]
        for k in silinecekler:
            del FUND_CACHE[k]
        tefas_aktif_none = TEFAS_DURUM["aktif"] is None

    if tefas_aktif_none:
        test_kodu = DEFAULT_FUNDS[0] if DEFAULT_FUNDS else "AFT"
        get_pytefas_data([test_kodu], force_refresh=False)

    simdi = time.time()
    with STATE_LOCK:
        cache_kodlar = list(FUND_CACHE.keys())
        cache_adet = len(cache_kodlar)
        en_yakin_bitis = 0
        if FUND_CACHE:
            en_yakin_bitis = max(0, int(min(CACHE_SURESI - (simdi - v["ts"]) for v in FUND_CACHE.values())))
        tefas_durum_kopya = dict(TEFAS_DURUM)
        loglar_kopya = list(ISLEM_LOGLARI)
        last_str = LAST_LIVE_FETCH_STR if LAST_LIVE_FETCH_TS > 0 else None
        force_kalan = _get_force_cooldown_remaining(simdi)

    resp = jsonify({
        "uptime_sn": int(simdi - BASLANGIC_ZAMANI),
        "ram_mb": get_ram_mb(),
        "cache_adet": cache_adet,
        "cache_kodlar": cache_kodlar,
        "cache_kalan_sn": en_yakin_bitis,
        "cache_ttl": CACHE_SURESI,
        "force_cooldown_sec": FORCE_COOLDOWN_SEC,
        "force_cooldown_kalan_sn": force_kalan,
        "last_live_fetch": last_str,
        "admin_required": bool(ADMIN_TOKEN),
        "tefas_durum": tefas_durum_kopya,
        "loglar": loglar_kopya,
        "sunucu_saati": simdi_str()
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@app.route("/api/cache_temizle", methods=["POST"])
def api_cache_temizle():
    if not check_rate_limit(request):
        return jsonify({"ok": False, "mesaj": "Çok fazla istek gönderildi."}), 429
    if not is_authorized(request):
        log_ekle("Web Panel", "Cache Temizle", "Yetkisiz Deneme", 0.5, "Reddedildi")
        return jsonify({"ok": False, "mesaj": "Geçersiz yönetici şifresi!"}), 403

    with STATE_LOCK:
        adet = len(FUND_CACHE)
        FUND_CACHE.clear()
    gc.collect()
    log_ekle("Web Panel", "Cache Temizle", str(adet) + " fon silindi", 0.5, "Temizlendi")
    return jsonify({"ok": True, "silinen": adet, "cache_adet": 0})


# ============================================================
# ANA SAYFA (TEFAS SHEETS BRIDGE KONTROL MERKEZİ)
# ============================================================
HTML_PANEL = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="theme-color" content="#090d16">
<title>{{ app_title }} // Finans API Merkezi</title>
<style>
  :root {
    --bg: #090d16;
    --card: #111827;
    --border: #1f2937;
    --text: #f3f4f6;
    --muted: #9ca3af;
    --emerald: #10b981;
    --emerald-bg: rgba(16, 185, 129, 0.12);
    --amber: #f59e0b;
    --amber-bg: rgba(245, 158, 11, 0.12);
    --red: #ef4444;
    --red-bg: rgba(239, 68, 68, 0.12);
    --blue: #3b82f6;
    --blue-bg: rgba(59, 130, 246, 0.12);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background-color: var(--bg);
    color: var(--text);
    line-height: 1.5;
    padding: 24px 16px;
  }
  .container { max-width: 1080px; margin: 0 auto; }
  header {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 16px; margin-bottom: 20px; padding-bottom: 18px; border-bottom: 1px solid var(--border);
  }
  .brand h1 { font-size: 1.35rem; font-weight: 700; letter-spacing: 0.4px; display: flex; align-items: center; gap: 10px; }
  .brand span.ver { font-size: 0.75rem; background: var(--emerald-bg); color: var(--emerald); padding: 3px 8px; border-radius: 6px; border: 1px solid rgba(16,185,129,0.3); }
  .brand p { color: var(--muted); font-size: 0.85rem; margin-top: 3px; }
  .header-right { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
  .status-pill {
    display: inline-flex; align-items: center; gap: 8px; padding: 8px 14px;
    border-radius: 999px; font-size: 0.83rem; font-weight: 600; border: 1px solid var(--border);
    background: var(--card);
  }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--muted); }
  .dot.ok { background: var(--emerald); box-shadow: 0 0 8px var(--emerald); }
  .dot.err { background: var(--red); box-shadow: 0 0 8px var(--red); }
  .dot.wait { background: var(--amber); animation: pulse 1.2s infinite; }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }

  .sec-warn {
    background: var(--red-bg); border: 1px solid rgba(239, 68, 68, 0.35); color: #fca5a5;
    padding: 12px 16px; border-radius: 10px; font-size: 0.84rem; margin-bottom: 18px;
  }

  .lock-card {
    max-width: 440px; margin: 48px auto; background: var(--card); border: 1px solid var(--border);
    border-radius: 14px; padding: 28px; text-align: center;
  }
  .lock-card h2 { font-size: 1.15rem; margin-bottom: 8px; }
  .lock-card p { font-size: 0.85rem; color: var(--muted); margin-bottom: 18px; }
  .lock-card input[type="password"] {
    width: 100%; background: #0b101d; border: 1px solid var(--border); color: var(--text);
    padding: 11px 14px; border-radius: 8px; font-size: 0.92rem; margin-bottom: 12px; outline: none;
  }
  .lock-card input[type="password"]:focus { border-color: var(--emerald); }
  .lock-err { color: #f87171; font-size: 0.8rem; margin-top: 10px; min-height: 20px; }

  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 20px; }
  .stat-card {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px;
  }
  .stat-label { font-size: 0.76rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.5px; }
  .stat-val { font-size: 1.22rem; font-weight: 700; margin-top: 6px; font-variant-numeric: tabular-nums; }
  .stat-sub { font-size: 0.78rem; color: var(--muted); margin-top: 4px; }
  .ram-bar { height: 5px; background: #1f2937; border-radius: 4px; overflow: hidden; margin-top: 8px; }
  .ram-fill { height: 100%; background: var(--emerald); width: 12%; transition: width 0.4s; }
  .cache-tags { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .cache-tag { font-size: 0.7rem; background: var(--amber-bg); color: var(--amber); padding: 2px 6px; border-radius: 4px; font-weight: 600; }

  .panel {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 20px; margin-bottom: 20px;
  }
  .panel-header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 14px; }
  .panel-title { font-size: 1rem; font-weight: 600; }

  .quick-btns { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
  button {
    cursor: pointer; font-family: inherit; font-size: 0.82rem; font-weight: 600;
    border-radius: 8px; padding: 7px 12px; border: 1px solid var(--border);
    background: #1a2234; color: var(--text); transition: all 0.15s;
  }
  button:hover { background: #243049; border-color: #374151; }
  button.primary { background: var(--emerald); color: #052e16; border-color: var(--emerald); }
  button.primary:hover { background: #34d399; }
  button.portfolio { background: var(--blue-bg); color: #60a5fa; border-color: rgba(59,130,246,0.35); }
  button.portfolio:hover { background: rgba(59,130,246,0.22); }
  button.danger { background: var(--red-bg); color: #f87171; border-color: rgba(239,68,68,0.3); }
  button.danger:hover { background: rgba(239,68,68,0.22); }

  .search-row { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 16px; }
  input[type="text"] {
    flex: 1; min-width: 220px; background: #0b101d; border: 1px solid var(--border);
    color: var(--text); padding: 10px 14px; border-radius: 8px; font-size: 0.9rem;
    text-transform: uppercase; outline: none;
  }
  input[type="text"]:focus { border-color: var(--emerald); }

  .meta-strip {
    display: flex; flex-wrap: wrap; gap: 16px; align-items: center; font-size: 0.8rem;
    color: var(--muted); background: #0b101d; padding: 10px 14px; border-radius: 8px;
    border: 1px solid var(--border); margin-bottom: 14px;
  }
  .badge { padding: 2px 8px; border-radius: 6px; font-weight: 600; font-size: 0.75rem; }
  .badge.cache { background: var(--amber-bg); color: var(--amber); }
  .badge.live { background: var(--emerald-bg); color: var(--emerald); }
  .badge.err { background: var(--red-bg); color: var(--red); }

  .endpoint-bar {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
    background: #0b101d; border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px;
    margin-top: 14px; font-size: 0.78rem; color: var(--muted);
  }
  .toggle-label { display: inline-flex; align-items: center; gap: 6px; font-size: 0.8rem; color: var(--muted); cursor: pointer; }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th { text-align: left; color: var(--muted); font-weight: 600; padding: 10px 12px; border-bottom: 1px solid var(--border); font-size: 0.76rem; text-transform: uppercase; }
  td { padding: 11px 12px; border-bottom: 1px solid rgba(31,41,55,0.6); font-variant-numeric: tabular-nums; }
  tr:last-child td { border-bottom: none; }
  .pos { color: var(--emerald); font-weight: 600; }
  .neg { color: var(--red); font-weight: 600; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .empty-state { text-align: center; padding: 28px; color: var(--muted); font-size: 0.88rem; }

  footer {
    margin-top: 28px; padding-top: 18px; border-top: 1px solid var(--border);
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; font-size: 0.78rem; color: var(--muted);
  }
  footer a { color: #60a5fa; text-decoration: none; }
  footer a:hover { text-decoration: underline; }
  .disclaimer {
    width: 100%; background: rgba(245, 158, 11, 0.06); border: 1px solid rgba(245, 158, 11, 0.2);
    color: #d1d5db; padding: 10px 14px; border-radius: 8px; font-size: 0.76rem; margin-bottom: 8px;
  }
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="brand">
      <h1>{{ app_title }} <span class="ver">{{ app_version }}</span></h1>
      <p>{{ app_subtitle }}</p>
    </div>
    <div class="header-right">
      <div class="status-pill" id="piyasaPill">
        <span class="dot wait" id="piyasaDot"></span>
        <span id="piyasaText">Piyasa Saati...</span>
      </div>
      <div class="status-pill" id="tefasPill" style="display:none;">
        <span class="dot wait" id="tefasDot"></span>
        <span id="tefasText">TEFAS Kontrol Ediliyor...</span>
      </div>
      <button class="danger" id="logoutBtn" style="display:none;" onclick="panelKilitle()">Kilitle</button>
    </div>
  </header>

  {% if not admin_required %}
  <div class="sec-warn">
    <strong>Güvenlik Uyarısı:</strong> Sunucuda <code>ADMIN_TOKEN</code> tanımlanmamış. Panel ve API uç noktaları şu an herkese açık. Kendi kurulumunuzda mutlaka Render <strong>Environment</strong> sekmesinden <code>ADMIN_TOKEN</code> belirleyin.
  </div>
  {% endif %}

  <div class="lock-card" id="lockPanel" style="display:none;">
    <h2>Korumalı Kontrol Paneli</h2>
    <p>Bu sunucuda <strong>ADMIN_TOKEN</strong> erişim koruması aktif. Devam etmek için yönetici anahtarınızı girin.</p>
    <input type="password" id="tokenInput" placeholder="Erişim Anahtarı (ADMIN_TOKEN)">
    <button class="primary" style="width:100%;" onclick="panelGirisYap()">Panele Giriş Yap</button>
    <div class="lock-err" id="lockErr"></div>
  </div>

  <div id="mainDashboard" style="display:none;">
    <div class="grid-4">
      <div class="stat-card">
        <div class="stat-label">Kesintisiz Uptime</div>
        <div class="stat-val mono" id="uptimeVal">--:--:--</div>
        <div class="stat-sub">Keep-Alive Uyku Korumalı</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Sunucu Bellek (RAM)</div>
        <div class="stat-val mono" id="ramVal">-- MB / 512 MB</div>
        <div class="ram-bar"><div class="ram-fill" id="ramFill"></div></div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Önbellek (Cache) Havuzu</div>
        <div class="stat-val mono" id="cacheVal">0 Fon</div>
        <div class="stat-sub" id="cacheSub">TTL: {{ cache_dk }} Dakika</div>
        <div class="cache-tags" id="cacheTags"></div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Son TEFAS Kontrolü</div>
        <div class="stat-val mono" style="font-size:1rem;" id="lastCheckVal">-</div>
        <div class="stat-sub" id="tefasMsgSub">Bekleniyor...</div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">Canlı Fon Sorgulama & Test Laboratuvarı (YAT / EMK / BYF)</div>
        <button class="danger" onclick="cacheTemizle()">Önbelleği Temizle</button>
      </div>

      <div class="quick-btns">
        <button class="portfolio" onclick="hizliTest('{{ default_funds_str }}')">Örnek Sepet ({{ default_funds_str }})</button>
        {% for fon in default_funds %}
        <button onclick="hizliTest('{{ fon }}')">{{ fon }}</button>
        {% endfor %}
      </div>

      <div class="search-row">
        <input type="text" id="kodInput" placeholder="Fon kodlarını virgülle yazın (Örn: AFT, GUH, KZL)" value="{{ default_funds_str }}">
        <button class="primary" onclick="fonSorgula(false)">Fiyatları Getir</button>
        <button style="background:#1a2234; color:#f3f4f6; border-color:#1f2937;" onclick="fonSorgula(true)">Zorla Canlı Çek</button>
      </div>

      <div class="meta-strip" id="metaStrip" style="display:none;">
        <span>Kaynak: <span id="metaKaynak"></span></span>
        <span>Son Çekim: <strong class="mono" id="metaZaman">-</strong></span>
        <span>Bülten Tarihi: <strong class="mono" id="metaBulten">-</strong></span>
        <span>Yanıt: <strong class="mono" id="metaSure">-</strong></span>
        <span>Sepet Ort. Değişim: <strong class="mono" id="metaOrt">-</strong></span>
        <span id="metaGeriSayimWrap" style="display:none;">Cache Kalan: <strong class="mono" style="color:var(--amber);" id="metaGeriSayim">-</strong></span>
      </div>

      <div id="sonucAlani">
        <div class="empty-state">Yukarıdaki hazır sepet butonuna tıklayarak veya fon kodu yazarak anlık test yapabilirsiniz.</div>
      </div>

      <div class="endpoint-bar">
        <span>Google Sheets API Uçları: <strong style="color:var(--emerald);">/toplu_fiyat & /toplu_degisim</strong></span>
        <button onclick="endpointKopyala()" id="copyBtn">Test JSON Linkini Kopyala</button>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">Son API İstek Geçmişi (Canlı Log)</div>
        <div style="display:flex; align-items:center; gap:12px;">
          <label class="toggle-label">
            <input type="checkbox" id="autoLogCheck" checked> 30 sn Otomatik İzle
          </label>
          <button onclick="sistemDurumuYukle()">Logları Yenile</button>
        </div>
      </div>
      <div id="logAlani">
        <div class="empty-state">Henüz kaydedilmiş istek yok.</div>
      </div>
    </div>
  </div>

  <footer>
    <div class="disclaimer">
      <strong>Yasal Uyarı:</strong> Bu yazılım yalnızca kişisel portföy takibi ve teknik veri entegrasyonu amacıyla açık kaynak olarak sunulmuştur; herhangi bir yatırım tavsiyesi niteliği taşımaz.
    </div>
    <div>Geliştirici: <strong>Haktan Eren Koçan</strong> • İletişim: <a href="mailto:haktanerenkocan@gmail.com">haktanerenkocan@gmail.com</a></div>
    <div>Lisans: <strong>GNU AGPL-3.0</strong> • <a href="https://github.com/haktanerenkocan-ai/tefas-sheets-bridge" target="_blank" rel="noopener">GitHub Deposu</a></div>
  </footer>
</div>

<script>
  var uptimeSn = 0;
  var aktifGeriSayimSn = 0;
  var adminRequired = {{ 'true' if admin_required else 'false' }};
  var cacheTtlVarsayilan = {{ cache_ttl }};
  var sessionToken = sessionStorage.getItem('tefas_admin_token') || "";

  function authHeaders(extra) {
    var h = Object.assign({}, extra || {});
    if (sessionToken) {
      h['X-Api-Key'] = encodeURIComponent(sessionToken);
    }
    return h;
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function piyasaDurumuGuncelle() {
    var trNow = new Date(new Date().toLocaleString("en-US", { timeZone: "Europe/Istanbul" }));
    var gun = trNow.getDay();
    var saat = trNow.getHours();
    var dot = document.getElementById('piyasaDot');
    var text = document.getElementById('piyasaText');

    if (gun === 0 || gun === 6) {
      dot.className = 'dot err';
      text.textContent = 'Hafta Sonu (Piyasa Kapalı)';
      text.style.color = '#9ca3af';
    } else if (saat >= 9 && saat < 18) {
      dot.className = 'dot ok';
      text.textContent = 'TEFAS İşlem Saatleri (Açık)';
      text.style.color = '#10b981';
    } else {
      dot.className = 'dot wait';
      text.textContent = 'Seans Dışı (Son Bülten Geçerli)';
      text.style.color = '#f59e0b';
    }
  }

  function formatSure(sn) {
    var gun = Math.floor(sn / 86400);
    var saat = Math.floor((sn % 86400) / 3600);
    var dk = Math.floor((sn % 3600) / 60);
    var s = sn % 60;
    var zaman = pad2(saat) + ':' + pad2(dk) + ':' + pad2(s);
    return gun > 0 ? (gun + 'g ' + zaman) : zaman;
  }

  function formatDkSn(sn) {
    var dk = Math.floor(sn / 60);
    var s = sn % 60;
    return pad2(dk) + ':' + pad2(s);
  }

  function escapeHtml(str) {
    var map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(str).replace(/[&<>"']/g, function(m) { return map[m]; });
  }

  function panelGoster(acik) {
    document.getElementById('mainDashboard').style.display = acik ? 'block' : 'none';
    document.getElementById('tefasPill').style.display = acik ? 'inline-flex' : 'none';
    document.getElementById('lockPanel').style.display = acik ? 'none' : 'block';
    document.getElementById('logoutBtn').style.display = (acik && adminRequired) ? 'inline-block' : 'none';
  }

  async function panelGirisYap() {
    var val = document.getElementById('tokenInput').value.trim();
    if (!val) {
      document.getElementById('lockErr').textContent = 'Lütfen erişim anahtarını girin.';
      return;
    }
    sessionToken = val;
    sessionStorage.setItem('tefas_admin_token', val);
    document.getElementById('lockErr').textContent = '';
    var ok = await sistemDurumuYukle();
    if (!ok) {
      sessionToken = "";
      sessionStorage.removeItem('tefas_admin_token');
      document.getElementById('lockErr').textContent = 'Hatalı erişim anahtarı!';
    }
  }

  function panelKilitle() {
    sessionToken = "";
    sessionStorage.removeItem('tefas_admin_token');
    document.getElementById('tokenInput').value = '';
    panelGoster(false);
  }

  function cacheKartSifirla() {
    document.getElementById('cacheVal').textContent = '0 Fon Kayıtlı';
    document.getElementById('cacheSub').textContent = 'Önbellek şu an boş';
    document.getElementById('cacheTags').innerHTML = '';
    aktifGeriSayimSn = 0;
    document.getElementById('metaGeriSayimWrap').style.display = 'none';
  }

  setInterval(function() {
    if (uptimeSn > 0) {
      uptimeSn++;
      document.getElementById('uptimeVal').textContent = formatSure(uptimeSn);
    }
    if (aktifGeriSayimSn > 0) {
      aktifGeriSayimSn--;
      document.getElementById('metaGeriSayim').textContent = formatDkSn(aktifGeriSayimSn);
    }
  }, 1000);

  setInterval(function() {
    piyasaDurumuGuncelle();
    if (document.getElementById('mainDashboard').style.display !== 'none' && document.getElementById('autoLogCheck').checked) {
      sistemDurumuYukle();
    }
  }, 30000);

  function tefasRozetGuncelle(durum, extraInfo) {
    var dot = document.getElementById('tefasDot');
    var text = document.getElementById('tefasText');
    var sub = document.getElementById('tefasMsgSub');
    var last = document.getElementById('lastCheckVal');

    last.textContent = durum.son_kontrol || '-';
    var mesaj = durum.mesaj || '';
    if (extraInfo && extraInfo.force_cooldown_kalan_sn > 0) {
      mesaj += (mesaj ? ' • ' : '') + 'Force bekleme: ' + extraInfo.force_cooldown_kalan_sn + ' sn';
    }
    sub.textContent = mesaj;

    if (durum.aktif === true) {
      dot.className = 'dot ok';
      text.textContent = 'TEFAS AKTİF (Çevrimiçi)';
      text.style.color = '#10b981';
    } else if (durum.aktif === false) {
      dot.className = 'dot err';
      text.textContent = 'TEFAS BAKIMDA / ERİŞİLEMİYOR';
      text.style.color = '#ef4444';
    } else {
      dot.className = 'dot wait';
      text.textContent = 'Kontrol Ediliyor...';
    }
  }

  async function sistemDurumuYukle() {
    try {
      var res = await fetch('/api/sistem_durumu?t=' + Date.now(), {
        cache: 'no-store',
        headers: authHeaders()
      });
      if (res.status === 403) {
        panelGoster(false);
        return false;
      }
      var data = await res.json();
      panelGoster(true);

      uptimeSn = data.uptime_sn;
      adminRequired = Boolean(data.admin_required);
      document.getElementById('uptimeVal').textContent = formatSure(uptimeSn);

      var ram = data.ram_mb;
      document.getElementById('ramVal').textContent = ram + ' MB / 512 MB';
      var yuzde = Math.min(100, Math.round((ram / 512) * 100));
      var fill = document.getElementById('ramFill');
      fill.style.width = yuzde + '%';
      fill.style.background = yuzde > 80 ? '#ef4444' : (yuzde > 60 ? '#f59e0b' : '#10b981');

      if (data.cache_adet > 0) {
        document.getElementById('cacheVal').textContent = data.cache_adet + ' Fon Kayıtlı';
        document.getElementById('cacheSub').textContent = 'En yakın yenileme: ' + formatDkSn(data.cache_kalan_sn);
        var kodlar = data.cache_kodlar || [];
        document.getElementById('cacheTags').innerHTML = kodlar.map(function(k) {
          return '<span class="cache-tag mono">' + escapeHtml(k) + '</span>';
        }).join('');
      } else {
        cacheKartSifirla();
      }

      tefasRozetGuncelle(data.tefas_durum, { force_cooldown_kalan_sn: data.force_cooldown_kalan_sn || 0 });
      loglariCiz(data.loglar);
      return true;
    } catch (e) {
      console.error(e);
      return false;
    }
  }

  function loglariCiz(loglar) {
    var alan = document.getElementById('logAlani');
    if (!loglar || loglar.length === 0) {
      alan.innerHTML = '<div class="empty-state">Henüz kaydedilmiş istek yok.</div>';
      return;
    }
    var html = '<table><thead><tr><th>Saat</th><th>Kaynak</th><th>İşlem / Fonlar</th><th>Mod</th><th>Süre</th><th>Durum</th></tr></thead><tbody>';
    for (var i = 0; i < loglar.length; i++) {
      var l = loglar[i];
      var badgeCls = (l.durum.indexOf('Başarılı') !== -1 || l.durum.indexOf('Temizlendi') !== -1)
        ? 'live'
        : (l.durum.indexOf('Cache (Bekleme') !== -1 ? 'cache' : 'err');
      html += '<tr>' +
        '<td class="mono">' + escapeHtml(l.zaman) + '</td>' +
        '<td>' + escapeHtml(l.kaynak) + '</td>' +
        '<td class="mono">' + escapeHtml(l.endpoint) + '</td>' +
        '<td>' + escapeHtml(l.detay) + '</td>' +
        '<td class="mono">' + l.sure_ms + ' ms</td>' +
        '<td><span class="badge ' + badgeCls + '">' + escapeHtml(l.durum) + '</span></td>' +
        '</tr>';
    }
    html += '</tbody></table>';
    alan.innerHTML = html;
  }

  function hizliTest(kodlar) {
    document.getElementById('kodInput').value = kodlar;
    fonSorgula(false);
  }

  async function fonSorgula(force) {
    var raw = document.getElementById('kodInput').value.trim();
    if (!raw) return;

    var alan = document.getElementById('sonucAlani');
    alan.innerHTML = '<div class="empty-state">TEFAS verileri sorgulanıyor, lütfen bekleyin...</div>';

    try {
      var url = '/api/panel_test?kodlar=' + encodeURIComponent(raw) + '&force=' + (force ? '1' : '0') + '&t=' + Date.now();
      var res = await fetch(url, {
        cache: 'no-store',
        headers: authHeaders()
      });
      if (res.status === 403) {
        panelKilitle();
        return;
      }
      var data = await res.json();
      if (!res.ok) {
        alan.innerHTML = '<div class="empty-state">' + escapeHtml(data.error || 'Sorgu hatası.') + '</div>';
        return;
      }

      tefasRozetGuncelle(data.tefas_durum, { force_cooldown_kalan_sn: data.force_cooldown_kalan || 0 });

      var kodlar = Object.keys(data.sonuclar);
      if (kodlar.length === 0) {
        alan.innerHTML = '<div class="empty-state">Sonuç bulunamadı.</div>';
        return;
      }

      var ilk = data.sonuclar[kodlar[0]];
      var hepsiCache = kodlar.every(function(k) { return data.sonuclar[k].kaynak === 'CACHE'; });
      var tamHata = kodlar.every(function(k) { return data.sonuclar[k].durum === 'TEFAS_HATA'; });

      var gecerliDegisimler = kodlar
        .filter(function(k) { return data.sonuclar[k].durum === 'OK' && typeof data.sonuclar[k].degisim === 'number'; })
        .map(function(k) { return data.sonuclar[k].degisim; });

      var ortDeg = 0;
      if (gecerliDegisimler.length > 0) {
        var toplam = gecerliDegisimler.reduce(function(a, b) { return a + b; }, 0);
        ortDeg = (toplam / gecerliDegisimler.length) * 100;
      }

      var ortEl = document.getElementById('metaOrt');
      ortEl.textContent = (ortDeg > 0 ? '+' : '') + '%' + ortDeg.toFixed(2);
      ortEl.style.color = ortDeg > 0 ? '#10b981' : (ortDeg < 0 ? '#ef4444' : '#f3f4f6');

      var metaStrip = document.getElementById('metaStrip');
      metaStrip.style.display = 'flex';
      document.getElementById('metaZaman').textContent = ilk.cekim_zamani;
      document.getElementById('metaBulten').textContent = ilk.bulten_tarihi;
      document.getElementById('metaSure').textContent = data.sure_ms + ' ms';

      var kaynakEl = document.getElementById('metaKaynak');
      var geriWrap = document.getElementById('metaGeriSayimWrap');

      if (tamHata) {
        var errText = data.hata_mesaj
          ? data.hata_mesaj
          : ((data.retry_after && data.retry_after > 0)
            ? ('TEFAS Bekleme (' + data.retry_after + ' sn)')
            : 'TEFAS Yanıt Vermedi (Bakım / Hata)');
        kaynakEl.innerHTML = '<span class="badge err">' + escapeHtml(errText) + '</span>';
        geriWrap.style.display = 'none';
        aktifGeriSayimSn = 0;
      } else if (hepsiCache) {
        if (data.force_cooldown_kalan && data.force_cooldown_kalan > 0) {
          kaynakEl.innerHTML = '<span class="badge cache">Önbellekten (Zorla Yenileme Beklemede: ' + data.force_cooldown_kalan + ' sn)</span>';
        } else {
          kaynakEl.innerHTML = '<span class="badge cache">Önbellekten (Cache)</span>';
        }
        var kalanlar = kodlar.map(function(k) { return data.sonuclar[k].kalan_sn; });
        var minKalan = Math.min.apply(null, kalanlar);
        aktifGeriSayimSn = minKalan;
        document.getElementById('metaGeriSayim').textContent = formatDkSn(minKalan);
        geriWrap.style.display = 'inline';
      } else if (data.force_cooldown_kalan && data.force_cooldown_kalan > 0) {
        kaynakEl.innerHTML = '<span class="badge live">Karma (Kısmi Canlı / Bekleme: ' + data.force_cooldown_kalan + ' sn)</span>';
        aktifGeriSayimSn = cacheTtlVarsayilan;
        document.getElementById('metaGeriSayim').textContent = formatDkSn(cacheTtlVarsayilan);
        geriWrap.style.display = 'inline';
      } else {
        kaynakEl.innerHTML = '<span class="badge live">Canlı TEFAS Verisi</span>';
        aktifGeriSayimSn = cacheTtlVarsayilan;
        document.getElementById('metaGeriSayim').textContent = formatDkSn(cacheTtlVarsayilan);
        geriWrap.style.display = 'inline';
      }

      var html = '<table><thead><tr><th>Fon Kodu</th><th>Güncel Fiyat (₺)</th><th>Günlük Değişim</th><th>Bülten Tarihi</th><th>Kaynak</th></tr></thead><tbody>';

      for (var i = 0; i < kodlar.length; i++) {
        var k = kodlar[i];
        var d = data.sonuclar[k];

        if (d.durum === 'KOD_YOK') {
          html += '<tr>' +
            '<td class="mono" style="font-weight:700;">' + escapeHtml(k) + '</td>' +
            '<td class="mono neg">KOD YOK</td>' +
            '<td class="mono neg">KOD YOK</td>' +
            '<td class="mono">-</td>' +
            '<td><span class="badge err">Bulunamadı</span></td>' +
            '</tr>';
          continue;
        }

        if (d.durum === 'TEFAS_HATA') {
          html += '<tr>' +
            '<td class="mono" style="font-weight:700;">' + escapeHtml(k) + '</td>' +
            '<td class="mono neg">HATA</td>' +
            '<td class="mono neg">-</td>' +
            '<td class="mono">-</td>' +
            '<td><span class="badge err">TEFAS Kesinti</span></td>' +
            '</tr>';
          continue;
        }

        var yuzde = (d.degisim * 100).toFixed(2);
        var degCls = d.degisim > 0 ? 'pos' : (d.degisim < 0 ? 'neg' : '');
        var degIsaret = d.degisim > 0 ? '+' : '';
        var kBadge = d.kaynak === 'CACHE'
          ? '<span class="badge cache">Cache</span>'
          : '<span class="badge live">' + escapeHtml(d.kaynak) + '</span>';
        var fiyatStr = d.fiyat.toFixed(6) + ' ₺';

        html += '<tr>' +
          '<td class="mono" style="font-weight:700;">' + escapeHtml(k) + '</td>' +
          '<td class="mono">' + fiyatStr + '</td>' +
          '<td class="mono ' + degCls + '">' + degIsaret + '%' + yuzde + '</td>' +
          '<td class="mono">' + escapeHtml(d.bulten_tarihi) + '</td>' +
          '<td>' + kBadge + '</td>' +
          '</tr>';
      }
      html += '</tbody></table>';
      alan.innerHTML = html;

      sistemDurumuYukle();
    } catch (e) {
      alan.innerHTML = '<div class="empty-state">Sunucuya bağlanırken hata oluştu.</div>';
    }
  }

  async function cacheTemizle() {
    var res = await fetch('/api/cache_temizle', {
      method: 'POST',
      cache: 'no-store',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({})
    });
    if (res.status === 403) {
      alert("Yetkisiz işlem: Oturum anahtarı geçersiz.");
      panelKilitle();
      return;
    }
    cacheKartSifirla();
    document.getElementById('sonucAlani').innerHTML = '<div class="empty-state">Önbellek temizlendi. Güncel veri çekmek için fon sorgulayabilirsiniz.</div>';
    document.getElementById('metaStrip').style.display = 'none';
    await sistemDurumuYukle();
  }

  function endpointKopyala() {
    var raw = document.getElementById('kodInput').value.trim().toUpperCase() || '{{ default_funds_str }}';
    var url = window.location.origin + '/toplu_fiyat?kodlar=' + encodeURIComponent(raw);
    navigator.clipboard.writeText(url);
    var btn = document.getElementById('copyBtn');
    btn.textContent = 'Kopyalandı!';
    setTimeout(function() { btn.textContent = 'Test JSON Linkini Kopyala'; }, 2000);
  }

  document.getElementById('kodInput').addEventListener('keydown', function(e) {
    if (e.key === 'Enter') fonSorgula(false);
  });

  document.getElementById('tokenInput').addEventListener('keydown', function(e) {
    if (e.key === 'Enter') panelGirisYap();
  });

  piyasaDurumuGuncelle();
  if (adminRequired && !sessionToken) {
    panelGoster(false);
  } else {
    sistemDurumuYukle();
  }
</script>
</body>
</html>
"""


@app.route("/")
def home():
    return render_template_string(
        HTML_PANEL,
        app_version=APP_VERSION,
        app_title=APP_TITLE,
        app_subtitle=APP_SUBTITLE,
        default_funds=DEFAULT_FUNDS,
        default_funds_str=",".join(DEFAULT_FUNDS),
        cache_ttl=CACHE_SURESI,
        cache_dk=max(1, CACHE_SURESI // 60),
        admin_required=bool(ADMIN_TOKEN)
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
