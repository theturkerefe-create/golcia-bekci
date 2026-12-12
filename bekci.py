"""GOLCIA BOT bekçisi: Trendyol, Hepsiburada ve golcia.com'daki ilanları çeker, son halle
karşılaştırır, değişiklik varsa ntfy ile telefona bildirim atar. Değişiklik yoksa sessiz.

  py -I bekci.py            # normal tur: ilanlar + Trendyol yorumları (golcia.com saatin ilk çeyreğinde)
  py -I bekci.py --hepsi    # golcia.com dahil her şeye bak
  py -I bekci.py --arama    # Trendyol arama sırası raporu (sorgular.txt, günde bir, 21:30)
  py -I bekci.py --dene     # bildirim atmadan ekrana yaz, durumu kaydetme
  py -I bekci.py --kontrol  # kendi kendini test et

Ortam: NTFY_TOPIC (gizli kanal adı). Durum: durum.json, arama.json (ilk tur referans olur).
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
ARAMA = os.path.join(KOK, "arama.json")
RAPOR = os.path.join(KOK, "rapor.md")
NABIZ = os.path.join(KOK, "nabiz")  # son turun zamanı; durum.json'u her turda commit'lememek için ayrı
RAPOR_LINK = "https://github.com/theturkerefe-create/golcia-bekci/blob/main/rapor.md"
TRENDYOL_MAGAZA = 1246745
ARAMA_SAYFA = 4  # ponytail: 4 x 36 = ilk 144 sonuç; daha aşağısını müşteri görmüyor
S = requests.Session(impersonate="chrome")

# Trendyol'un açık uç noktaları (trendyol-scraper'daki gibi, tarayıcı yok)
TY_GW = "https://apigw.trendyol.com"
TY_SF = {"channelId": 1, "countryCode": "TR", "language": "tr", "storefrontId": 1, "culture": "tr-TR"}
TY_HDR = {"accept": "application/json", "origin": "https://www.trendyol.com",
          "referer": "https://www.trendyol.com/", "x-agentname": "web", "x-platform": "web"}
TY_CKZ = {"storefrontId": "1", "countryCode": "TR", "language": "tr", "platform": "web"}


def al(url, **kw):
    r = S.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r


def ty(yol, params):
    return al(TY_GW + yol, params=params, headers=TY_HDR, cookies=TY_CKZ).json()


# ---- platformlar: her biri {anahtar: {"ad", "fiyat", ["stok"]}} döndürür ----

def trendyol():
    out = {}
    for sayfa in range(1, 20):
        q = f"sr/?channelId=1&pi={sayfa}&pageSize=20&mid={TRENDYOL_MAGAZA}"
        urunler = ty("/discovery-sellerstore-gateway-service/api/search/", {"q": q, **TY_SF}).get("products") or []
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
        if e.get("ad") and y.get("ad") and e["ad"] != y["ad"]:
            satir.append(f"✏️ ad değişti: {kisa(e['ad'])} → {kisa(y['ad'])}")
        if e.get("stok") != y.get("stok"):
            satir.append(f"{'✅' if y.get('stok') == 'var' else '⚠️'} stok {e.get('stok')} → {y.get('stok')}: {kisa(y['ad'])}")
        if e.get("fiyat") and y.get("fiyat") and abs(e["fiyat"] - y["fiyat"]) > 0.01:
            satir.append(f"💸 fiyat {tl(e['fiyat'])} → {tl(y['fiyat'])}: {kisa(y['ad'])}")
    return sorted(satir)


def yorum_kontrol(eski):
    """Mağazanın en yeni 20 yorumu; daha önce görülmemiş, son 3 günde yazılmış 1-3★ yorum → satır.
    ponytail: yıldız dağılımı kullanılmıyor; Trendyol'un iki sunucusu farklı toplam döndürüyor (258/324, 10 Ara)."""
    j = ty("/discovery-sellerstore-gateway-service/api/ugc/product-reviews",
           {"sellerId": TRENDYOL_MAGAZA, "page": 0, "size": 20, **TY_SF})
    liste = j["productReviews"]["content"]
    if not liste:
        raise RuntimeError("yorum verisi boş")
    yeni = {"gorulen": sorted({x["id"] for x in liste} | set((eski or {}).get("gorulen", [])))[-300:]}
    if not eski:
        return [], yeni
    satir, sinir = [], (time.time() - 3 * 86400) * 1000
    for x in liste:
        if x["id"] in eski["gorulen"] or x["rate"] > 3 or (x.get("createdDate") or 0) < sinir:
            continue
        yorum = re.sub(r"\s+", " ", x.get("comment") or "").strip()
        satir.append(f"{'⭐' * x['rate']} {kisa((x.get('product') or {}).get('title'))}: “{yorum[:200]}”")
    return satir, yeni


def kisa(ad):
    ad = re.sub(r"^GOLCIA\s+", "", ad or "?")
    return ad if len(ad) <= 60 else ad[:57] + "…"


def tl(x):
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def bildir(baslik, metin, oncelik=5, link=None):
    yerel = os.path.join(KOK, ".ntfy")  # bu PC'de kanal adı burada; GitHub'da NTFY_TOPIC secret'ı
    konu = os.environ.get("NTFY_TOPIC") or (open(yerel).read().strip() if os.path.exists(yerel) else "")
    if not konu:
        print("(NTFY_TOPIC yok, bildirim atılmadı)")
        return
    # JSON ile: başlıktaki Türkçe harfler HTTP header'ında bozuluyor
    j = {"topic": konu.strip(), "title": baslik, "message": metin[:3500], "priority": oncelik, "tags": ["robot"]}
    if link:
        j["click"] = link
    requests.post("https://ntfy.sh/", json=j, timeout=30).raise_for_status()


def kaydet(yol, veri):
    with open(yol, "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False, indent=1, sort_keys=True)


def main():
    dene = "--dene" in sys.argv
    hepsi = "--hepsi" in sys.argv or time.gmtime().tm_min < 15
    durum = json.load(open(DURUM, encoding="utf-8")) if os.path.exists(DURUM) else {}
    mesaj, hata_mesaj = [], []
    bugun = time.strftime("%Y-%m-%d")
    # Bot durup geri geldiyse Efe bilsin (GitHub zamanlayıcısı 10–12 Ara'da turları atladı)
    son = int(open(NABIZ).read()) if os.path.exists(NABIZ) else durum.get("son_tur")
    if son and time.time() - son > 3600:
        hata_mesaj.append(f"⚠️ Bot {(time.time() - son) / 3600:.0f} saat çalışmadı "
                          f"(son tur {time.strftime('%d.%m %H:%M', time.gmtime(son + 3 * 3600))}); şimdi yeniden çalışıyor.")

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
            ad_degisen = sum(x.startswith("✏️") for x in d)
            if ad == "Trendyol" and ad_degisen:  # BEYIN §7: 14 gün sonra etkiyi ölç
                tarih = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 14 * 86400))
                hat = durum.setdefault("hatirlat", [])
                if not any(h["tarih"] == tarih for h in hat):  # aynı gün birden çok turda değişse de tek hatırlatma
                    hat.append({"tarih": tarih, "metin": f"{bugun} günü Trendyol ilan adları değişti. "
                                                         "14 gün doldu: arama sırası raporuna ve Sheet satışlarına bak (BEYIN §7)."})
        print(f"{ad}: {len(yeni)} ilan")
        durum[ad] = {"ilanlar": yeni, "hata": False}

    try:
        satir, durum["yorum"] = yorum_kontrol(durum.get("yorum"))
        if satir:
            mesaj.append("Trendyol yorum\n" + "\n".join(satir))
        if durum.get("yorum_hata"):
            hata_mesaj.append("Trendyol yorumları yine okunuyor.")
        durum["yorum_hata"] = False
        print(f"yorum: {len(durum['yorum']['gorulen'])} görülen yorum")
    except Exception as e:
        print(f"yorum: HATA {e}")
        if not durum.get("yorum_hata"):
            hata_mesaj.append(f"Trendyol yorumları okunamadı: {str(e)[:120]}")
        durum["yorum_hata"] = True

    bekleyen = durum.get("hatirlat", [])
    mesaj += [f"⏰ {h['metin']}" for h in bekleyen if h["tarih"] <= bugun]
    durum["hatirlat"] = [h for h in bekleyen if h["tarih"] > bugun]

    metin = "\n\n".join(mesaj + hata_mesaj)
    if metin:
        print(metin)
        if not dene:
            adet = sum(m.count("\n") or 1 for m in mesaj) or len(hata_mesaj)
            bildir(f"GOLCIA BOT: {adet} değişiklik" if mesaj else "GOLCIA BOT: okuma sorunu", metin,
                   5 if mesaj else 3)
    if not dene:
        durum.pop("son_tur", None)
        kaydet(DURUM, durum)
        with open(NABIZ, "w") as f:
            f.write(str(int(time.time())))


# ---- arama sırası ----

def sira(q):
    """GOLCIA'nın bu aramadaki ilk ilanı: [sıra, ürün] ya da None (ilk 144'te yok)."""
    for pi in range(1, ARAMA_SAYFA + 1):
        j = ty("/discovery-sfint-search-service/api/search/products/",
               {"q": q, "pi": pi, "pageSize": 36, "channelId": 1})
        urunler = (j.get("data") or j).get("products") or []
        for i, p in enumerate(urunler):
            if p.get("merchantId") == TRENDYOL_MAGAZA:
                return [(pi - 1) * 36 + i + 1, urun_kisa(p.get("name"))]
        if len(urunler) < 36:
            return None
        time.sleep(0.3)
    return None


def urun_kisa(ad):
    m = re.match(r"(.{0,40}?\d+(?:[.,]\d+)?\s*(?:ml|lt|litre|l|cm)\b)", ad or "", re.I)
    return (m.group(1) if m else (ad or "?")[:30]).strip()


def arama_satir(q, e, y, ilk):
    """(emoji'li satır, tür). e/y: [sıra, ürün] ya da None."""
    if y:
        if ilk or not e:
            em, tur = ("📍" if ilk else "🆕"), "yeni"
        elif y[0] < e[0]:
            em, tur = f"🟢⬆️{e[0] - y[0]}", "yukari"
        elif y[0] > e[0]:
            em, tur = f"🔴⬇️{y[0] - e[0]}", "asagi"
        else:
            em, tur = "⚪", "ayni"
        return f"{em} {y[0]}. {q} · {y[1]}", tur
    if e:
        return f"❌ {q}: {e[0]}. → ilk {ARAMA_SAYFA * 36}'da yok", "dustu"
    return None, "yok"


def arama_main():
    dene = "--dene" in sys.argv
    tarih = time.strftime("%d.%m.%Y")
    if not dene and os.path.exists(RAPOR) and tarih in open(RAPOR, encoding="utf-8").readline():
        print("bugünün raporu zaten gönderildi")  # zamanlayıcı + döngü ikisi de başlatırsa iki rapor gitmesin
        return
    sorgular = [l.strip() for l in open(os.path.join(KOK, "sorgular.txt"), encoding="utf-8") if l.strip()]
    eski = json.load(open(ARAMA, encoding="utf-8")) if os.path.exists(ARAMA) else {}
    ilk = not eski
    yeni, hata, bas = {}, 0, time.time()
    for q in sorgular:
        try:
            yeni[q] = sira(q)
        except Exception as e:
            hata += 1
            yeni[q] = eski.get(q)  # okunamadı: dünkü değer kalır, "düştü" denmez
            print(f"{q}: HATA {e}")
            if hata > 30 and hata > len(yeni) / 3:
                break  # Trendyol engelliyorsa boşuna devam etme
        time.sleep(0.3)
    for q in sorgular[len(yeni):]:  # erken kesildiyse kalanlar dünkü değerle
        yeni[q] = eski.get(q)
    print(f"{len(yeni)} arama, {hata} hata, {time.time() - bas:.0f} sn")

    satirlar, sayac = [], {}
    for q in sorted(yeni, key=lambda q: (yeni[q] or [9999])[0]):
        s, tur = arama_satir(q, eski.get(q), yeni[q], ilk)
        sayac[tur] = sayac.get(tur, 0) + 1
        if s:
            satirlar.append(s)
    ozet = (f"{len(yeni) - sayac.get('yok', 0) - sayac.get('dustu', 0)}/{len(sorgular)} aramada ilk "
            f"{ARAMA_SAYFA * 36}'dayız. " + ("İlk ölçüm, yarından itibaren değişim." if ilk else
            f"⬆️{sayac.get('yukari', 0)} ⬇️{sayac.get('asagi', 0)} ⚪{sayac.get('ayni', 0)} "
            f"🆕{sayac.get('yeni', 0)} ❌{sayac.get('dustu', 0)}"))
    if hata:
        ozet += f"\n⚠️ {hata} arama okunamadı (dünkü değer kullanıldı)."
    yoklar = [q for q in sorgular if not yeni.get(q) and not eski.get(q)]

    with open(RAPOR, "w", encoding="utf-8") as f:
        f.write(f"# Trendyol arama sırası — {tarih}\n\n{ozet}\n\n" + "\n".join(f"- {s}" for s in satirlar) +
                f"\n\n## İlk {ARAMA_SAYFA * 36}'da olmadığımız aramalar ({len(yoklar)})\n\n" + ", ".join(yoklar) + "\n")

    # ntfy mesajı ~3500 bayt: satırları parçalara böl
    parcalar, cur = [], ozet + "\n"
    for s in satirlar:
        if len((cur + s).encode()) > 3300:
            parcalar.append(cur)
            cur = ""
        cur += s + "\n"
    parcalar.append(cur + f"\nİlk {ARAMA_SAYFA * 36}'da olmadığımız {len(yoklar)} arama: tam liste için dokun.")
    print("\n".join(parcalar))
    if dene:
        return
    # GitHub'da erken bittiyse 21:30'u (18:30 UTC) bekle
    if os.environ.get("GITHUB_ACTIONS"):
        g = time.gmtime()
        kalan = (18 * 3600 + 30 * 60) - (g.tm_hour * 3600 + g.tm_min * 60 + g.tm_sec)
        if 0 < kalan < 3600:
            time.sleep(kalan)
    for i, p in enumerate(parcalar, 1):
        bildir(f"Arama sırası {tarih}" + (f" ({i}/{len(parcalar)})" if len(parcalar) > 1 else ""), p, 3, RAPOR_LINK)
    kaydet(ARAMA, yeni)


def _kontrol():
    global al, ty
    a = {"1": {"ad": "A", "fiyat": 10.0, "stok": "var"}, "2": {"ad": "B", "fiyat": 5.0}, "4": {"ad": "D1", "fiyat": 2.0}}
    b = {"1": {"ad": "A", "fiyat": 12.5, "stok": "yok"}, "3": {"ad": "C", "fiyat": 1.0}, "4": {"ad": "D2", "fiyat": 2.0}}
    d = fark(a, b)
    assert any("yeni ilan: C" in x for x in d) and any("kalktı/kapandı: B" in x for x in d)
    assert any("stok var → yok" in x for x in d) and any("10,00 TL → 12,50 TL" in x for x in d)
    assert "✏️ ad değişti: D1 → D2" in d
    assert fark(a, a) == []

    # golcia.com sayfası okunamazsa eski kayıt korunur ("kalktı" alarmı yok)
    def sahte_al(url, **kw):
        if "x-urun" in url:
            raise RuntimeError()
        return type("R", (), {"text": "<loc>https://golcia.com/x-urun</loc>"})()
    gercek_al, gercek_ty = al, ty
    try:
        al = sahte_al
        eski = {"S1": {"ad": "X", "fiyat": 1.0, "stok": "var", "url": "https://golcia.com/x-urun"}}
        assert golcia(eski) == eski

        # yorum: ilk tur sessiz; sonra yeni 2★ yorum + yorumsuz 1★ puan yakalanır, 5★ sessiz
        simdi = time.time() * 1000
        y1 = [{"id": 1, "rate": 5, "comment": "güzel", "product": {"title": "GOLCIA Max 777 ml"}, "createdDate": simdi}]
        ty = lambda yol, p: {"productReviews": {"content": y1}}
        satir, durum_y = yorum_kontrol(None)
        assert satir == []
        y2 = [{"id": 2, "rate": 2, "comment": "çok  küçük", "product": {"title": "GOLCIA Mini 60 ml"}, "createdDate": simdi},
              {"id": 3, "rate": 5, "comment": "süper", "product": {"title": "X"}, "createdDate": simdi},
              {"id": 4, "rate": 1, "comment": "eski", "product": {"title": "X"}, "createdDate": simdi - 9 * 86400e3}] + y1
        ty = lambda yol, p: {"productReviews": {"content": y2}}
        satir, durum_y2 = yorum_kontrol(durum_y)
        assert satir == ["⭐⭐ Mini 60 ml: “çok küçük”"], satir
        assert yorum_kontrol(durum_y2)[0] == []  # aynı yorum ikinci kez gelmez

        # arama sırası: 2. sayfada 5. sırada → 41
        def sahte_ty(yol, p):
            urunler = [{"merchantId": 1, "name": "x"}] * 36
            if p["pi"] == 2:
                urunler = urunler[:4] + [{"merchantId": TRENDYOL_MAGAZA, "name": "Max 777 ml Mikrodalga"}] + urunler[5:]
            return {"data": {"products": urunler}}
        ty = sahte_ty
        assert sira("x") == [41, "Max 777 ml"]
    finally:
        al, ty = gercek_al, gercek_ty

    assert arama_satir("q", [10, "A"], [7, "A"], False)[1] == "yukari"
    assert arama_satir("q", [10, "A"], [12, "A"], False)[0].startswith("🔴⬇️2 12.")
    assert arama_satir("q", [10, "A"], [10, "A"], False)[1] == "ayni"
    assert arama_satir("q", None, [10, "A"], False)[1] == "yeni"
    assert arama_satir("q", [10, "A"], None, False)[1] == "dustu"
    assert arama_satir("q", None, None, False) == (None, "yok")
    print("kontrol tamam")


if __name__ == "__main__":
    if "--kontrol" in sys.argv:
        _kontrol()
    elif "--arama" in sys.argv:
        arama_main()
    else:
        main()
