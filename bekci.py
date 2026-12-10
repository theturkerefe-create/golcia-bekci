"""GOLCIA BOT bekçisi: Trendyol, Hepsiburada ve golcia.com'daki ilanları çeker, son halle
karşılaştırır, değişiklik varsa ntfy ile telefona bildirim atar. Değişiklik yoksa sessiz.

  py -I bekci.py            # normal tur (golcia.com sadece saatin ilk çeyreğinde)
  py -I bekci.py --hepsi    # golcia.com dahil her şeye bak
  py -I bekci.py --dene     # bildirim atmadan değişiklikleri ekrana yaz, durumu kaydetme

Ortam: NTFY_TOPIC (gizli kanal adı). Durum: durum.json (ilk tur referans olur).
"""
import html
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from curl_cffi import requests

KOK = os.path.dirname(os.path.abspath(__file__))
DURUM = os.path.join(KOK, "durum.json")
TRENDYOL_MAGAZA = 1246745
S = requests.Session(impersonate="chrome")


def al(url, **kw):
    r = S.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r


# ---- platformlar: her biri {anahtar: {"ad", "fiyat", ["stok"]}} döndürür ----

def trendyol():
    # ponytail: Trendyol'un açık mağaza uç noktası (trendyol-scraper'daki gibi, tarayıcı yok)
    gw = "https://apigw.trendyol.com/discovery-sellerstore-gateway-service/api/search/"
    sf = {"channelId": 1, "countryCode": "TR", "language": "tr", "storefrontId": 1, "culture": "tr-TR"}
    hdr = {"accept": "application/json", "origin": "https://www.trendyol.com",
           "referer": "https://www.trendyol.com/", "x-agentname": "web", "x-platform": "web"}
    ckz = {"storefrontId": "1", "countryCode": "TR", "language": "tr", "platform": "web"}
    out = {}
    for sayfa in range(1, 20):
        q = f"sr/?channelId=1&pi={sayfa}&pageSize=20&mid={TRENDYOL_MAGAZA}"
        urunler = al(gw, params={"q": q, **sf}, headers=hdr, cookies=ckz).json().get("products") or []
        for p in urunler:
            fiyat = (p.get("price") or {}).get("discountedPrice") or \
                (p.get("singlePrice") or {}).get("salePriceNumeric") or (p.get("price") or {}).get("current")
            out[str(p.get("contentId") or p.get("id"))] = {"ad": p.get("name"), "fiyat": fiyat}
        if len(urunler) < 20:
            break
    return out


def hepsiburada():
    p = al("https://www.hepsiburada.com/magaza/golcia").text
    out = {}
    for m in re.finditer(r'"sku":"(HBCV\w+)","trackingInfo":[^,]*,"url":"([^"]*magaza=GOLCIA)"', p):
        once = p[max(0, m.start() - 4000):m.start()]
        ad = re.findall(r'"name":"([^"]{20,})"', once)
        fiyat = re.findall(r'"price":([\d.]+)', once)
        out[m.group(1)] = {"ad": ad[-1] if ad else m.group(2), "fiyat": float(fiyat[-1]) if fiyat else None}
    return out


def golcia(eski):
    # ponytail: ikas vitrin API'si ürünleri boş döndürüyor; ürün sayfaları tek tek okunuyor (116 sayfa, saatte bir)
    xml = al("https://golcia.com/products.xml").text
    linkler = re.findall(r"<loc>([^<]+)</loc>", xml)
    if not linkler:
        raise RuntimeError("ürün listesi boş")
    desen = re.compile(r'"sellPrice":([\d.]+)[^{}]*?\}\],"sellIfOutOfStock":\w+,"sku":"([^"]+)",'
                       r'"stocks":\[\{"stockCount":(-?[\d.]+)')
    ad_desen = re.compile(r'<title>([^<|]+)')
    out = {}

    def oku(url):
        for _ in range(2):
            try:
                return url, al(url, max_redirects=5).text
            except Exception:
                time.sleep(2)
        return url, ""

    with ThreadPoolExecutor(6) as ex:
        for url, p in ex.map(oku, linkler):
            if not p:  # sayfa okunamadı: o ürün "kalktı" sayılmasın, eski hali korunur
                out.update({k: v for k, v in eski.items() if v.get("url") == url})
                continue
            ad = html.unescape((ad_desen.search(p) or [None, url])[1]).strip()
            # Her sayfa aynı 4 "öne çıkan" ürünü de gömüyor; sadece sayfanın kendi ürünü (JSON-LD'deki sku) alınır.
            kendi = set(re.findall(r'"sku":"([^"]+)","mpn"', p))
            hepsi = desen.findall(p)
            varyant = [v for v in hepsi if v[1] in kendi] or hepsi[-1:]
            for fiyat, sku, adet in varyant:
                out[sku] = {"ad": f"{ad} [{sku}]" if len(varyant) > 1 else ad, "url": url,
                            "fiyat": float(fiyat), "stok": "var" if float(adet) > 0 else "yok"}
    return out


PLATFORMLAR = {"Trendyol": trendyol, "Hepsiburada": hepsiburada, "golcia.com": golcia}


# ---- karşılaştırma ----

def fark(eski, yeni):
    satir = []
    for k in yeni.keys() - eski.keys():
        satir.append(f"🆕 yeni ilan: {kisa(yeni[k]['ad'])}")
    for k in eski.keys() - yeni.keys():
        satir.append(f"❌ kalktı/kapandı: {kisa(eski[k]['ad'])}")
    for k in eski.keys() & yeni.keys():
        e, y = eski[k], yeni[k]
        if e.get("stok") != y.get("stok"):
            satir.append(f"{'✅' if y.get('stok') == 'var' else '⚠️'} stok {e.get('stok')} → {y.get('stok')}: {kisa(y['ad'])}")
        if e.get("fiyat") and y.get("fiyat") and abs(e["fiyat"] - y["fiyat"]) > 0.01:
            satir.append(f"💸 fiyat {tl(e['fiyat'])} → {tl(y['fiyat'])}: {kisa(y['ad'])}")
    return sorted(satir)


def kisa(ad):
    ad = re.sub(r"^GOLCIA\s+", "", ad or "?")
    return ad if len(ad) <= 60 else ad[:57] + "…"


def tl(x):
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def bildir(baslik, metin, oncelik=5):
    yerel = os.path.join(KOK, ".ntfy")  # bu PC'de kanal adı burada; GitHub'da NTFY_TOPIC secret'ı
    konu = os.environ.get("NTFY_TOPIC") or (open(yerel).read().strip() if os.path.exists(yerel) else "")
    if not konu:
        print("(NTFY_TOPIC yok, bildirim atılmadı)")
        return
    # JSON ile: başlıktaki Türkçe harfler HTTP header'ında bozuluyor
    requests.post("https://ntfy.sh/", json={"topic": konu.strip(), "title": baslik, "message": metin[:3500],
                                            "priority": oncelik, "tags": ["robot"]}, timeout=30).raise_for_status()


def main():
    dene = "--dene" in sys.argv
    hepsi = "--hepsi" in sys.argv or time.gmtime().tm_min < 15
    durum = json.load(open(DURUM, encoding="utf-8")) if os.path.exists(DURUM) else {}
    mesaj, hata_mesaj = [], []

    for ad, fn in PLATFORMLAR.items():
        if fn is golcia and not hepsi:
            continue
        eski = durum.get(ad, {})
        try:
            yeni = fn(eski.get("ilanlar", {})) if fn is golcia else fn()
            # Sayfa bozuk gelip "her şey kalktı" spam'i olmasın: ilan sayısı yarıdan aza düştüyse okuma hatası say.
            if not yeni or (eski.get("ilanlar") and len(yeni) < len(eski["ilanlar"]) / 2):
                raise RuntimeError(f"{len(yeni)} ilan geldi (önceki {len(eski.get('ilanlar', {}))})")
        except Exception as e:
            print(f"{ad}: HATA {e}")
            if not eski.get("hata"):  # sadece ilk hatada haber ver
                hata_mesaj.append(f"{ad} okunamadı: {str(e)[:120]}")
            eski["hata"] = True
            durum[ad] = eski
            continue
        if eski.get("hata"):
            hata_mesaj.append(f"{ad} yine okunuyor.")
        if "ilanlar" not in eski:
            mesaj.append(f"{ad}\n📋 ilk kayıt: {len(yeni)} ilan (bundan sonra sadece değişiklik)")
        else:
            d = fark(eski["ilanlar"], yeni)
            if d:
                mesaj.append(f"{ad}\n" + "\n".join(d))
        print(f"{ad}: {len(yeni)} ilan")
        durum[ad] = {"ilanlar": yeni, "hata": False}

    metin = "\n\n".join(mesaj + hata_mesaj)
    if metin:
        print(metin)
        if not dene:
            adet = sum(m.count("\n") for m in mesaj) or len(hata_mesaj)
            bildir(f"GOLCIA BOT: {adet} değişiklik" if mesaj else "GOLCIA BOT: okuma sorunu", metin,
                   5 if mesaj else 3)
    if not dene:
        with open(DURUM, "w", encoding="utf-8") as f:
            json.dump(durum, f, ensure_ascii=False, indent=1, sort_keys=True)


def _kontrol():
    a = {"1": {"ad": "A", "fiyat": 10.0, "stok": "var"}, "2": {"ad": "B", "fiyat": 5.0}}
    b = {"1": {"ad": "A", "fiyat": 12.5, "stok": "yok"}, "3": {"ad": "C", "fiyat": 1.0}}
    d = fark(a, b)
    assert any("yeni ilan: C" in x for x in d) and any("kalktı/kapandı: B" in x for x in d)
    assert any("stok var → yok" in x for x in d) and any("10,00 TL → 12,50 TL" in x for x in d)
    assert fark(a, a) == []
    # golcia.com sayfası okunamazsa eski kayıt korunur ("kalktı" alarmı yok)
    global al
    gercek, al = al, lambda url, **kw: (_ for _ in ()).throw(RuntimeError()) if "x-urun" in url else         type("R", (), {"text": "<loc>https://golcia.com/x-urun</loc>"})()
    try:
        eski = {"S1": {"ad": "X", "fiyat": 1.0, "stok": "var", "url": "https://golcia.com/x-urun"}}
        assert golcia(eski) == eski
    finally:
        al = gercek
    print("kontrol tamam")


if __name__ == "__main__":
    _kontrol() if "--kontrol" in sys.argv else main()
