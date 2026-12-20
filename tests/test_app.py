import threading
import time
import pandas as pd
import pytest
import app as bridge


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    with bridge.STATE_LOCK:
        bridge.FUND_CACHE.clear()
        bridge.RATE_LIMIT_BUCKETS.clear()
        bridge.ISLEM_LOGLARI.clear()
        bridge.TEFAS_DURUM.clear()
        bridge.TEFAS_DURUM.update({
            "aktif": None,
            "mesaj": "Henüz kontrol edilmedi",
            "son_kontrol": "-",
        })
    monkeypatch.setattr(bridge, "TEFAS_COOLDOWN_UNTIL", 0.0)
    monkeypatch.setattr(bridge, "LAST_LIVE_FETCH_TS", 0.0)
    monkeypatch.setattr(bridge, "LAST_LIVE_FETCH_STR", "-")
    monkeypatch.setattr(bridge, "FORCE_COOLDOWN_SEC", 45)
    monkeypatch.setattr(bridge, "ADMIN_TOKEN", "")
    monkeypatch.setattr(bridge, "RATE_LIMIT_PER_MIN", 60)
    monkeypatch.setattr(bridge, "UNAUTH_RATE_LIMIT_PER_MIN", 20)
    monkeypatch.setattr(bridge, "FETCH_LOCK_WAIT_SEC", 10.0)


def mock_df(rows):
    return pd.DataFrame(rows)


def test_health_minimal(monkeypatch):
    client = bridge.app.test_client()
    res = client.get("/health")
    data = res.get_json()
    assert res.status_code == 200
    assert data["version"] == bridge.APP_VERSION
    assert data["force_cooldown_sec"] == 45
    assert data["force_cooldown_kalan_sn"] == 0
    assert data["tefas_cooldown_kalan_sn"] == 0
    assert data["last_live_fetch_ts"] is None
    assert data["last_live_fetch"] is None
    assert data["tefas_aktif"] is None
    assert "ram_mb" not in data
    assert "cache_adet" not in data


def test_normal_fetch_and_cache(monkeypatch):
    calls = {"count": 0}

    def fake_fetch(start, end, kind="YAT"):
        calls["count"] += 1
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-14", "price": 1.00},
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.05},
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    r1 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r1.status_code == 200
    assert r1.get_json() == {"AFT": 1.05}
    assert calls["count"] == 1

    # İkinci istek cache'ten gelmeli
    r2 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r2.status_code == 200
    assert r2.get_json() == {"AFT": 1.05}
    assert calls["count"] == 1

    # Bekleme süresi dolmadan gelen force=1 cache'i korumalı
    r_cd = client.get("/toplu_fiyat?kodlar=AFT&force=1")
    assert r_cd.status_code == 200
    assert r_cd.get_json() == {"AFT": 1.05}
    assert calls["count"] == 1

    # Bekleme süresi dolduktan sonra force=1 cache'i atlamalı
    monkeypatch.setattr(bridge, "LAST_LIVE_FETCH_TS", time.time() - bridge.FORCE_COOLDOWN_SEC - 1)
    r3 = client.get("/toplu_fiyat?kodlar=AFT&force=1")
    assert r3.status_code == 200
    assert r3.get_json() == {"AFT": 1.05}
    assert calls["count"] == 2


def test_force_cooldown_uses_cache_and_updates_health(monkeypatch):
    calls = {"count": 0}

    def fake_fetch(start, end, kind="YAT"):
        calls["count"] += 1
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.05}
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    # İlk canlı çekim
    r1 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r1.status_code == 200
    assert r1.headers.get("X-Data-Source") == "live"
    assert calls["count"] == 1

    # /health son canlı çekim ve kalan cooldown süresini göstermeli
    h = client.get("/health").get_json()
    assert isinstance(h["last_live_fetch_ts"], int)
    assert isinstance(h["last_live_fetch"], str) and h["last_live_fetch"] != "-"
    assert h["force_cooldown_kalan_sn"] >= 1
    assert h["tefas_aktif"] is True

    # Bekleme penceresi içindeki force=1 önbellekten dönmeli
    r2 = client.get("/toplu_fiyat?kodlar=AFT&force=1")
    assert r2.status_code == 200
    assert r2.get_json() == {"AFT": 1.05}
    assert calls["count"] == 1
    assert r2.headers.get("X-Data-Source") == "cache-cooldown"
    assert int(r2.headers.get("X-Force-Cooldown-Remaining")) >= 1

    # Panel testi de cooldown bilgisini döndürmeli
    p = client.get("/api/panel_test?kodlar=AFT&force=1")
    assert p.status_code == 200
    pdata = p.get_json()
    assert pdata["force_cooldown_kalan"] >= 1
    assert pdata["sonuclar"]["AFT"]["kaynak"] == "CACHE"
    assert calls["count"] == 1

    # Bekleme süresi dolunca force=1 yeniden canlı çekmeli
    monkeypatch.setattr(bridge, "LAST_LIVE_FETCH_TS", time.time() - bridge.FORCE_COOLDOWN_SEC - 1)
    r3 = client.get("/toplu_fiyat?kodlar=AFT&force=1")
    assert r3.status_code == 200
    assert r3.headers.get("X-Data-Source") == "live"
    assert calls["count"] == 2


def test_force_cooldown_still_fetches_uncached_fund(monkeypatch):
    calls = {"count": 0}

    def fake_fetch(start, end, kind="YAT"):
        calls["count"] += 1
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.05},
                {"fund_code": "KZL", "date": "2026-12-15", "price": 25.00},
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    r1 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r1.status_code == 200
    assert calls["count"] == 1

    # KZL önbellekte olmadığı için cooldown sırasında da çekilmeli; AFT cache'ten gelmeli
    r2 = client.get("/toplu_fiyat?kodlar=AFT,KZL&force=1")
    assert r2.status_code == 200
    assert r2.get_json() == {"AFT": 1.05, "KZL": 25.00}
    assert calls["count"] == 2
    assert r2.headers.get("X-Data-Source") == "mixed-cooldown"


def test_force_cooldown_zero_disables_limit(monkeypatch):
    monkeypatch.setattr(bridge, "FORCE_COOLDOWN_SEC", 0)
    calls = {"count": 0}

    def fake_fetch(start, end, kind="YAT"):
        calls["count"] += 1
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.05}
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    assert client.get("/toplu_fiyat?kodlar=AFT").status_code == 200
    assert client.get("/toplu_fiyat?kodlar=AFT&force=1").status_code == 200
    assert calls["count"] == 2


def test_partial_outage_returns_valid_funds(monkeypatch):
    def fake_fetch(start, end, kind="YAT"):
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 2.50}
            ])
        raise RuntimeError("EMK/BYF geçici kesinti")

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    res = client.get("/toplu_fiyat?kodlar=AFT,XYZ")
    assert res.status_code == 200
    body = res.get_json()
    assert body["AFT"] == 2.50
    assert body["XYZ"] == "HATA"


def test_full_outage_returns_503(monkeypatch):
    def fake_fetch(start, end, kind="YAT"):
        raise RuntimeError("TEFAS kapalı")

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    res = client.get("/toplu_fiyat?kodlar=AFT")
    assert res.status_code == 503


def test_invalid_code_returns_kod_yok(monkeypatch):
    def fake_fetch(start, end, kind="YAT"):
        return mock_df([
            {"fund_code": "AFT", "date": "2026-12-15", "price": 1.25}
        ])

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    res = client.get("/toplu_fiyat?kodlar=OLMAYAN")
    assert res.status_code == 200
    assert res.get_json() == {"OLMAYAN": "KOD YOK"}


def test_empty_other_kinds_return_kod_yok(monkeypatch):
    def fake_fetch(start, end, kind="YAT"):
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.25}
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    res = client.get("/toplu_fiyat?kodlar=OLMAYAN")
    assert res.status_code == 200
    assert res.get_json() == {"OLMAYAN": "KOD YOK"}
    assert bridge.TEFAS_DURUM["aktif"] is True


def test_all_kinds_empty_returns_503(monkeypatch):
    def fake_fetch(start, end, kind="YAT"):
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    res = client.get("/toplu_fiyat?kodlar=AFT")
    assert res.status_code == 503
    assert bridge.TEFAS_DURUM["aktif"] is False


def test_rate_limit_error_returns_fast_503_and_cooldown(monkeypatch):
    class TefasRateLimitError(Exception):
        def __init__(self, msg, retry_after=45):
            super().__init__(msg)
            self.retry_after = retry_after

    calls = {"count": 0}

    def fake_fetch(start, end, kind="YAT"):
        calls["count"] += 1
        raise TefasRateLimitError("Rate limit exceeded", retry_after=45)

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)
    client = bridge.app.test_client()

    r1 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r1.status_code == 503
    assert calls["count"] == 1
    body1 = r1.get_json()
    assert body1["retry_after"] == 45
    assert r1.headers.get("Retry-After") == "45"

    # Bekleme penceresi aktifken ikinci istek TEFAS'a gitmeden hızlıca 503 dönmeli
    r2 = client.get("/toplu_fiyat?kodlar=AFT")
    assert r2.status_code == 503
    assert calls["count"] == 1
    assert r2.get_json()["retry_after"] >= 1


def test_concurrent_cold_requests_single_flight(monkeypatch):
    calls = {"count": 0}
    counter_lock = threading.Lock()

    def fake_fetch(start, end, kind="YAT"):
        with counter_lock:
            calls["count"] += 1
        time.sleep(0.25)
        if kind == "YAT":
            return mock_df([
                {"fund_code": "AFT", "date": "2026-12-15", "price": 1.05}
            ])
        return pd.DataFrame()

    monkeypatch.setattr(bridge.tefas_crawler, "fetch", fake_fetch)

    results = []
    barrier = threading.Barrier(2)

    def worker():
        c = bridge.app.test_client()
        barrier.wait()
        res = c.get("/toplu_fiyat?kodlar=AFT")
        results.append((res.status_code, res.get_json()))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert calls["count"] == 1
    assert results == [(200, {"AFT": 1.05}), (200, {"AFT": 1.05})]


def test_fetch_lock_timeout_returns_503(monkeypatch):
    monkeypatch.setattr(bridge, "FETCH_LOCK_WAIT_SEC", 0.05)
    client = bridge.app.test_client()

    acquired = bridge.FETCH_LOCK.acquire(timeout=1.0)
    assert acquired
    try:
        res = client.get("/toplu_fiyat?kodlar=AFT")
        assert res.status_code == 503
        assert res.headers.get("Retry-After") == "5"
    finally:
        bridge.FETCH_LOCK.release()


def test_auth_header_only_and_utf8(monkeypatch):
    monkeypatch.setattr(bridge, "ADMIN_TOKEN", "Şifre_123!")
    monkeypatch.setitem(bridge.TEFAS_DURUM, "aktif", True)
    client = bridge.app.test_client()

    # Query param reddedilmeli
    r_query = client.get("/api/sistem_durumu?api_key=Şifre_123!")
    assert r_query.status_code == 403

    # URL-encoded header kabul edilmeli
    r_ok = client.get("/api/sistem_durumu", headers={"X-Api-Key": "%C5%9Eifre_123%21"})
    assert r_ok.status_code == 200


def test_auth_non_dict_json_returns_403_not_500(monkeypatch):
    monkeypatch.setattr(bridge, "ADMIN_TOKEN", "gizli_token")
    client = bridge.app.test_client()

    res = client.post("/api/cache_temizle", json=[1, 2, 3])
    assert res.status_code == 403


def test_rate_limit_blocks_excess_requests(monkeypatch):
    bridge.RATE_LIMIT_BUCKETS.clear()
    monkeypatch.setattr(bridge, "ADMIN_TOKEN", "")
    monkeypatch.setattr(bridge, "UNAUTH_RATE_LIMIT_PER_MIN", 3)
    client = bridge.app.test_client()

    # Proxy arkasında istemci IP'si X-Forwarded-For zincirinin sonuna eklenir
    for _ in range(3):
        res = client.get(
            "/toplu_fiyat",
            headers={"X-Forwarded-For": "5.5.5.5"},
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        )
        assert res.status_code == 200

    # İstemci başa sahte IP eklese bile sondaki gerçek IP (5.5.5.5) sabit kaldığı için limit aşılmalı
    blocked = client.get(
        "/toplu_fiyat",
        headers={"X-Forwarded-For": "1.2.3.4, 5.5.5.5"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    assert blocked.status_code == 429
