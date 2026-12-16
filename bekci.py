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
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor

from curl_cffi import requests

KOK = os.path.dirname(os.path.abspath(__file__))
DURUM = os.path.join(KOK, "durum.json")
ARAMA = os.path.join(KOK, "arama.json")
RAPOR = os.path.join(KOK, "rapor.md")
PUAN = os.path.join(KOK, "puan.json")  # ürün başına yıldız dağılımı, akşam raporunda dünle karşılaştırılır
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

TUR = {"🆕": "yeni ilan", "❌": "ilan kapandı", "✏️": "ad değişti", "⚠️": "stok bitti", "✅": "stok geldi",
       "💸": "fiyat değişti"}


def fark(eski, yeni, platform=""):
    """Her değişiklik ayrı blok: başta emoji + ne olduğu, altında ilanın TAM adı (renk/boy sonda olduğu için kesilmez)."""
    def link(k, v):
        if platform == "Trendyol":
            return f"\nhttps://www.trendyol.com/golcia/x-p-{k}"
        return f"\n{v['url']}" if v.get("url") else ""
    blok = []
    for k in yeni.keys() - eski.keys():
        blok.append(f"🆕 YENİ İLAN açıldı\n{tam(yeni[k]['ad'])}\nFiyat: {tl(yeni[k].get('fiyat'))}{link(k, yeni[k])}")
    for k in eski.keys() - yeni.keys():
        blok.append(f"❌ İLAN KAPANDI: mağazada artık görünmüyor (çoğu zaman stok bitince olur)\n{tam(eski[k]['ad'])}"
                    f"\nSon fiyatı: {tl(eski[k].get('fiyat'))}{link(k, eski[k])}")
    for k in eski.keys() & yeni.keys():
        e, y = eski[k], yeni[k]
        if e.get("ad") and y.get("ad") and e["ad"] != y["ad"]:
            blok.append(f"✏️ AD DEĞİŞTİ\nEski: {tam(e['ad'])}\nYeni: {tam(y['ad'])}{link(k, y)}")
        if e.get("stok") != y.get("stok"):
            blok.append(f"✅ STOK GELDİ\n{tam(y['ad'])}{link(k, y)}" if y.get("stok") == "var"
                        else f"⚠️ STOK BİTTİ\n{tam(y['ad'])}{link(k, y)}")
        if e.get("fiyat") and y.get("fiyat") and abs(e["fiyat"] - y["fiyat"]) > 0.01:
            yon = "düştü" if y["fiyat"] < e["fiyat"] else "arttı"
            blok.append(f"💸 FİYAT {yon.upper()}: {tl(e['fiyat'])} → {tl(y['fiyat'])} "
                        f"(%{abs(y['fiyat'] / e['fiyat'] - 1) * 100:.0f})\n{tam(y['ad'])}{link(k, y)}")
    return sorted(blok)


def ozet(bloklar):
    """Bildirim başlığı: '1 ilan kapandı, 2 fiyat değişti'."""
    say = {}
    for b in bloklar:
        t = next((v for e, v in TUR.items() if b.startswith(e)), None)
        if t:
            say[t] = say.get(t, 0) + 1
    return ", ".join(f"{n} {t}" for t, n in say.items())


def parcala(metin, sinir=3300):
    # ntfy mesajı ~4 KB: sığmazsa bölüm sınırından (boş satır) böl
    parcalar, cur = [], ""
    for bolum in metin.split("\n\n"):
        if cur and len((cur + bolum).encode()) > sinir:
            parcalar.append(cur.strip())
            cur = ""
        cur += bolum + "\n\n"
    parcalar.append(cur.strip())
    return parcalar


def yorum_kontrol(eski):
    """Mağazanın en yeni 20 yorumu (liste en yeniden eskiye, sadece yazılı yorumlar; yorumsuz puan burada yok).
    Daha önce görülmemiş, son 3 günde yazılmış her yazılı yorum (kaç yıldız olursa olsun) → ayrı bildirim:
    [(başlık, metin, öncelik, ürün linki, yorumlar linki)]."""
    j = ty("/discovery-sellerstore-gateway-service/api/ugc/product-reviews",
           {"sellerId": TRENDYOL_MAGAZA, "page": 0, "size": 20, **TY_SF})
    liste = j["productReviews"]["content"]
    if not liste:
        raise RuntimeError("yorum verisi boş")
    yeni = {"gorulen": sorted({x["id"] for x in liste} | set((eski or {}).get("gorulen", [])))[-300:]}
    if not eski:
        return [], yeni
    out, sinir = [], (time.time() - 3 * 86400) * 1000
    for x in reversed(liste):  # eskiden yeniye: telefonda en yenisi en üstte dursun
        yorum = re.sub(r"\s+", " ", x.get("comment") or "").strip()
        if x["id"] in eski["gorulen"] or not yorum or (x.get("createdDate") or 0) < sinir:
            continue
        p = x.get("product") or {}
        link = "https://www.trendyol.com" + (p.get("link") or f"/golcia/urun-p-{x.get('contentId')}")
        out.append((f"{'⭐' * x['rate']} yeni yorum: {urun_kisa(kisa(p.get('title')))}",
                    f"“{yorum[:1500]}”\n\n{kisa(p.get('title'))}\nİlana gitmek için dokun.",
                    5 if x["rate"] <= 3 else 3, link, link.split("?")[0] + "/yorumlar"))
    return out, yeni


def kisa(ad):
    ad = re.sub(r"^GOLCIA\s+", "", ad or "?")
    return ad if len(ad) <= 60 else ad[:57] + "…"


def tam(ad):
    return re.sub(r"^GOLCIA\s+", "", ad or "?")


def tl(x):
    if x is None:
        return "?"
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def bildir(baslik, metin, oncelik=5, link=None, yorum_link=None):
    yerel = os.path.join(KOK, ".ntfy")  # bu PC'de kanal adı burada; GitHub'da NTFY_TOPIC secret'ı
    konu = os.environ.get("NTFY_TOPIC") or (open(yerel).read().strip() if os.path.exists(yerel) else "")
    if not konu:
        print("(NTFY_TOPIC yok, bildirim atılmadı)")
        return
    # JSON ile: başlıktaki Türkçe harfler HTTP header'ında bozuluyor
    j = {"topic": konu.strip(), "title": baslik, "message": metin[:3500], "priority": oncelik, "tags": ["robot"]}
    if link:
        j["click"] = link
    if yorum_link:
        j["actions"] = [{"action": "view", "label": "Yorumları aç", "url": yorum_link}]
    requests.post("https://ntfy.sh/", json=j, timeout=30).raise_for_status()


def kaydet(yol, veri):
    with open(yol, "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False, indent=1, sort_keys=True)


def main():
    dene = "--dene" in sys.argv
    hepsi = "--hepsi" in sys.argv or time.gmtime().tm_min < 15
    durum = json.load(open(DURUM, encoding="utf-8")) if os.path.exists(DURUM) else {}
    mesaj, hata_mesaj, degisen = [], [], []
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
            d = fark(eski["ilanlar"], yeni, ad)
            if d:
                degisen += d
                mesaj.append(f"━━ {ad} ━━\n\n" + "\n\n".join(d))
            ad_degisen = sum(x.startswith("✏️") for x in d)
            if ad == "Trendyol" and ad_degisen:  # BEYIN §7: 14 gün sonra etkiyi ölç
                tarih = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 14 * 86400))
                hat = durum.setdefault("hatirlat", [])
                if not any(h["tarih"] == tarih for h in hat):  # aynı gün birden çok turda değişse de tek hatırlatma
                    hat.append({"tarih": tarih, "metin": f"{bugun} günü Trendyol ilan adları değişti. "
                                                         "14 gün doldu: arama sırası raporuna ve Sheet satışlarına bak (BEYIN §7)."})
        print(f"{ad}: {len(yeni)} ilan")
        durum[ad] = {"ilanlar": yeni, "hata": False}

    yorumlar = []
    try:
        yorumlar, durum["yorum"] = yorum_kontrol(durum.get("yorum"))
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
            baslik = f"GOLCIA BOT: {ozet(degisen) or 'hatırlatma'}" if mesaj else "GOLCIA BOT: okuma sorunu"
            parcalar = parcala(metin)
            for i, p in enumerate(parcalar, 1):
                bildir(baslik + (f" ({i}/{len(parcalar)})" if len(parcalar) > 1 else ""), p, 5 if mesaj else 3)
    for y in yorumlar:  # her yorum ayrı bildirim: dokununca kendi ilanı açılsın
        print("\n".join(map(str, y)))
        if not dene:
            bildir(*y)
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
    return m.group(1).strip() if m else textwrap.shorten(ad or "?", 28, placeholder="…")


# ---- değerlendirmeler (yorumsuz puanlar dahil) ----

def yildizlar(cid):
    """Ürünün yıldız dağılımı {"5": adet, ...}. Mağaza yorum listesinde yorumsuz puan yok; ürün özeti hepsini sayar
    (13 Ara: iki okuma aynı, mağaza listesindeki toplamla eşleşiyor)."""
    j = ty("/discovery-storefront-trproductgw-service/api/review-read/product-reviews/detailed",
           {"contentId": cid, "page": 0, "pageSize": 1, "channelId": 1})
    return {str(x["rate"]): x["count"] for x in j["result"]["summary"]["ratingCounts"]}


def puan_kontrol(eski, adlar):
    """Son rapordan beri gelen değerlendirmeler: ([(ürün, ["⭐⭐⭐⭐⭐ (5 yıldız)", ...])], yeni kayıt).
    eski/yeni: {contentId: {"ad", "yildiz"}}; adlar: durum.json'daki Trendyol ilanları {contentId: ad}."""
    yeni = {}
    for cid in sorted(set(adlar) | set(eski)):  # kapanan ilan da bakılır (eski siparişten puan gelebilir)
        try:
            yeni[cid] = {"ad": adlar.get(cid) or eski[cid]["ad"], "yildiz": yildizlar(cid)}
        except Exception as e:
            print(f"puan {cid}: HATA {e}")
            if cid in eski:
                yeni[cid] = eski[cid]  # okunamadı: dünkü kalır, yarın fark yine çıkar
        time.sleep(0.2)
    gelen = []
    for cid, v in yeni.items():
        if cid not in eski:
            continue  # ponytail: yeni ilan numarası ilk gün sadece kaydedilir (eski puanlar "yeni" sanılmasın)
        satir = ["⭐" * int(r) + f" ({r} yıldız)" for r in "54321"
                 for _ in range(v["yildiz"].get(r, 0) - eski[cid]["yildiz"].get(r, 0))]
        if satir:
            gelen.append((kisa(v["ad"]), satir))
    return sorted(gelen, key=lambda g: -len(g[1])), yeni


# ---- akşam raporu ----

def aksam_rapor(sorgular, eski, yeni, puanlar, tarih):
    """(telefona giden kısa metin, rapor.md). eski/yeni: {arama: [sıra, ürün] | None};
    puanlar: puan_kontrol sonucu, None = ilk kayıt."""
    N = ARAMA_SAYFA * 36
    ilk = not eski
    var = {q: yeni[q] for q in sorgular if yeni.get(q)}
    e = {q: eski.get(q) for q in sorgular}
    yuk = sorted(((e[q][0] - y[0], q) for q, y in var.items() if e[q] and y[0] < e[q][0]), reverse=True)
    dus = sorted((e[q][0] - y[0], q) for q, y in var.items() if e[q] and y[0] > e[q][0])
    ayni = [q for q, y in var.items() if e[q] and y[0] == e[q][0]]
    girdi = sorted((y[0], q) for q, y in var.items() if not e[q])
    cikti = sorted((e[q][0], q) for q in sorgular if e[q] and not yeni.get(q))
    yoklar = [q for q in sorgular if not yeni.get(q) and not e[q]]

    ust = ["⭐ DEĞERLENDİRMELER (dünkü rapordan beri)"]
    if puanlar is None:
        ust.append("İlk kayıt alındı; yarından itibaren gelenler burada.")
    elif not puanlar:
        ust.append("Yeni değerlendirme yok.")
    else:
        ust[0] += f": {sum(len(s) for _, s in puanlar)}"
        for ad, s in puanlar:
            ust += [f"{ad} ({len(s)})"] + s
    ust += ["", f"🔎 ARAMA SIRASI ({len(sorgular)} arama)",
            f"{len(var)} aramada ilk {N} üründeyiz" +
            ("" if ilk else f" (dün {sum(1 for v in eski.values() if v)})") + ".",
            "Sıra = o aramada kaçıncı ürünüz (1 = en üstte)."]
    if not ilk:
        ust += ["", "Dünden bugüne:", f"🟢 {len(yuk)} aramada yükseldik", f"🔴 {len(dus)} aramada düştük",
                f"⚪ {len(ayni)} aramada aynı kaldık", f"🆕 {len(girdi)} aramada yeni girdik",
                f"❌ {len(cikti)} aramada ilk {N}'ten çıktık"]

    tel = list(ust)
    ilk10 = sorted((y[0], q) for q, y in var.items() if y[0] <= 10)
    if ilk10:
        tel += ["", f"📍 İLK 10'DAYIZ ({len(ilk10)} arama)"]
        tel += [f"{s}. sıra · {q}" + (f" (dün {e[q][0]}.)" if e[q] else "" if ilk else " (dün yoktuk)")
                for s, q in ilk10]
    for bas, liste in [("🟢 EN ÇOK YÜKSELDİĞİMİZ", yuk), ("🔴 EN ÇOK DÜŞTÜĞÜMÜZ", dus)]:
        if liste:
            tel += ["", f"{bas} 5 ARAMA (dün → bugün)"]
            tel += [f"{q}: {e[q][0]}. → {var[q][0]}. sıra" for _, q in liste[:5]]
    if girdi and not ilk:
        tel += ["", "🆕 YENİ GİRDİĞİMİZ (en iyi 5)"] + [f"{q}: {s}. sıra" for s, q in girdi[:5]]
    if cikti:
        tel += ["", f"❌ İLK {N}'TEN ÇIKTIĞIMIZ (dünkü sırası en iyi 5)"] + [f"{q}: dün {s}." for s, q in cikti[:5]]
    tel += ["", "Tam liste ve hangi ürünümüzle çıktığımız için dokun."]

    md = [f"# GOLCIA akşam raporu — {tarih}", ""] + [x + "  " if x else "" for x in ust]
    md += ["", f"## İlk {N}'te olduğumuz aramalar (bugünkü sıraya göre)", "",
           "| Bugün | Dün | Arama | Ürünümüz |", "|---|---|---|---|"]
    for q in sorted(var, key=lambda q: var[q][0]):
        s, d = var[q][0], e[q][0] if e[q] else None
        dun = ("—" if ilk else "🆕 yoktuk") if d is None else \
            f"{d}. 🟢+{d - s}" if s < d else f"{d}. 🔴−{s - d}" if s > d else f"{d}. ⚪"
        md.append(f"| {s}. | {dun} | {q} | {var[q][1]} |")
    md += ["", f"## İlk {N}'ten çıktığımız aramalar ({len(cikti)})", ""] + [f"- {q} (dün {s}.)" for s, q in cikti]
    md += ["", f"## İlk {N}'te olmadığımız aramalar ({len(yoklar)})", "", ", ".join(yoklar), ""]
    return "\n".join(tel), "\n".join(md)


def arama_main():
    dene = "--dene" in sys.argv
    tarih = time.strftime("%d.%m.%Y")
    if not dene and os.path.exists(RAPOR) and tarih in open(RAPOR, encoding="utf-8").readline():
        print("bugünün raporu zaten gönderildi")  # zamanlayıcı + döngü ikisi de başlatırsa iki rapor gitmesin
        return
    sorgular = [l.strip() for l in open(os.path.join(KOK, "sorgular.txt"), encoding="utf-8") if l.strip()]
    eski = json.load(open(ARAMA, encoding="utf-8")) if os.path.exists(ARAMA) else {}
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

    # GitHub'da erken bittiyse 21:30'u (18:30 UTC) bekle; değerlendirmeler bekledikten sonra okunur (~1 dk sürer)
    if not dene and os.environ.get("GITHUB_ACTIONS"):
        g = time.gmtime()
        kalan = (18 * 3600 + 29 * 60) - (g.tm_hour * 3600 + g.tm_min * 60 + g.tm_sec)
        if 0 < kalan < 3600:
            time.sleep(kalan)
    durum = json.load(open(DURUM, encoding="utf-8")) if os.path.exists(DURUM) else {}
    adlar = {k: v["ad"] for k, v in durum.get("Trendyol", {}).get("ilanlar", {}).items()}
    eski_puan = json.load(open(PUAN, encoding="utf-8")) if os.path.exists(PUAN) else {}
    puanlar, yeni_puan = puan_kontrol(eski_puan, adlar)

    metin, md = aksam_rapor(sorgular, eski, yeni, puanlar if eski_puan else None, tarih)
    if hata:
        metin = f"⚠️ {hata} arama okunamadı (dünkü sıra kullanıldı).\n\n" + metin
    print(metin)
    if dene:
        return
    with open(RAPOR, "w", encoding="utf-8") as f:
        f.write(md)
    parcalar = parcala(metin)
    for i, p in enumerate(parcalar, 1):
        bildir(f"Akşam raporu {tarih}" + (f" ({i}/{len(parcalar)})" if len(parcalar) > 1 else ""), p, 3, RAPOR_LINK)
    kaydet(ARAMA, yeni)
    kaydet(PUAN, yeni_puan)


def _kontrol():
    global al, ty
    a = {"1": {"ad": "A", "fiyat": 10.0, "stok": "var"}, "2": {"ad": "B", "fiyat": 5.0}, "4": {"ad": "D1", "fiyat": 2.0}}
    b = {"1": {"ad": "A", "fiyat": 12.5, "stok": "yok"}, "3": {"ad": "C", "fiyat": 1.0}, "4": {"ad": "D2", "fiyat": 2.0}}
    uzun = "GOLCIA Kek ve Pasta Taşıma Kabı 30 cm Yuvarlak - Kilitli Kek Fanusu, Börek Saklama Kabı - Beyaz"
    a["2"]["ad"] = uzun
    d = fark(a, b, "Trendyol")
    assert any(x.startswith("🆕 YENİ İLAN") and "\nC\nFiyat: 1,00 TL" in x for x in d), d
    kapanan = next(x for x in d if x.startswith("❌ İLAN KAPANDI"))
    assert uzun[7:] + "\nSon fiyatı: 5,00 TL\nhttps://www.trendyol.com/golcia/x-p-2" in kapanan, kapanan  # renk kesilmez
    assert any(x.startswith("⚠️ STOK BİTTİ\nA") for x in d)
    assert any(x.startswith("💸 FİYAT ARTTI: 10,00 TL → 12,50 TL (%25)") for x in d)
    assert any(x.startswith("✏️ AD DEĞİŞTİ\nEski: D1\nYeni: D2") for x in d)
    assert fark(a, a) == []
    assert set(ozet(d).split(", ")) == {"1 fiyat değişti", "1 ilan kapandı", "1 stok bitti", "1 yeni ilan", "1 ad değişti"}, ozet(d)
    assert len(parcala("\n\n".join(["x" * 1000] * 10))) == 4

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

        # yorum: ilk tur sessiz; sonra her yeni yazılı yorum (5★ dahil) ayrı bildirim, eski ve yazısız olan gelmez
        simdi = time.time() * 1000
        link = "/golcia/mini-60-ml-p-1126286670?boutiqueId=61&merchantId=1246745"
        y1 = [{"id": 1, "rate": 5, "comment": "güzel", "product": {"title": "GOLCIA Max 777 ml"}, "createdDate": simdi}]
        ty = lambda yol, p: {"productReviews": {"content": y1}}
        satir, durum_y = yorum_kontrol(None)
        assert satir == []
        y2 = [{"id": 3, "rate": 5, "comment": "süper", "product": {"title": "Family 527 ml"}, "createdDate": simdi},
              {"id": 2, "rate": 2, "comment": "çok  küçük", "product": {"title": "GOLCIA Mini 60 ml", "link": link},
               "createdDate": simdi},
              {"id": 5, "rate": 4, "comment": " ", "product": {"title": "X"}, "createdDate": simdi},
              {"id": 4, "rate": 1, "comment": "eski", "product": {"title": "X"}, "createdDate": simdi - 9 * 86400e3}] + y1
        ty = lambda yol, p: {"productReviews": {"content": y2}}
        satir, durum_y2 = yorum_kontrol(durum_y)
        assert [s[0] for s in satir] == ["⭐⭐ yeni yorum: Mini 60 ml", "⭐⭐⭐⭐⭐ yeni yorum: Family 527 ml"], satir
        assert "“çok küçük”" in satir[0][1] and satir[0][2] == 5 and satir[1][2] == 3
        assert satir[0][3] == "https://www.trendyol.com" + link
        assert satir[0][4] == "https://www.trendyol.com/golcia/mini-60-ml-p-1126286670/yorumlar"
        assert yorum_kontrol(durum_y2)[0] == []  # aynı yorum ikinci kez gelmez

        # değerlendirme: yıldız farkı satır satır; yeni ilan numarası ilk gün sessiz; okunamayan ürün dünkü kalır
        dagilim = {"1": {"5": 12, "4": 3, "3": 0, "2": 0, "1": 1}, "2": {"5": 1}, "9": {"5": 4}}
        def sahte_puan(yol, p):
            if p["contentId"] == "3":
                raise RuntimeError()
            return {"result": {"summary": {"ratingCounts": [{"rate": int(r), "count": n}
                                                            for r, n in dagilim[p["contentId"]].items()]}}}
        ty = sahte_puan
        dun = {"1": {"ad": "Max 777 ml", "yildiz": {"5": 10, "4": 3, "3": 0, "2": 0, "1": 0}},
               "3": {"ad": "Z", "yildiz": {"5": 1}}, "9": {"ad": "Kapandı", "yildiz": {"5": 4}}}
        gelen, kayit = puan_kontrol(dun, {"1": "GOLCIA Max 777 ml", "2": "Yeni"})
        assert gelen == [("Max 777 ml", ["⭐⭐⭐⭐⭐ (5 yıldız)", "⭐⭐⭐⭐⭐ (5 yıldız)", "⭐ (1 yıldız)"])], gelen
        assert kayit["3"] == dun["3"] and kayit["2"]["yildiz"] == {"5": 1} and "9" in kayit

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

    # akşam raporu: dünle karşılaştırma bölümleri
    sorg = ["a", "b", "c", "d", "e", "f"]
    dun_a = {"a": [10, "X"], "b": [5, "X"], "c": [3, "X"], "d": None, "e": [50, "X"], "f": None}
    bug_a = {"a": [2, "X"], "b": [9, "X"], "c": [3, "X"], "d": [30, "X"], "e": None, "f": None}
    tel, md = aksam_rapor(sorg, dun_a, bug_a, [("Max 777 ml", ["⭐⭐⭐⭐ (4 yıldız)"])], "13.12.2026")
    for parca in ["⭐ DEĞERLENDİRMELER (dünkü rapordan beri): 1\nMax 777 ml (1)\n⭐⭐⭐⭐ (4 yıldız)",
                  "4 aramada ilk 144 üründeyiz (dün 4).", "🟢 1 aramada yükseldik", "🔴 1 aramada düştük",
                  "⚪ 1 aramada aynı kaldık", "🆕 1 aramada yeni girdik", "❌ 1 aramada ilk 144'ten çıktık",
                  "2. sıra · a (dün 10.)", "a: 10. → 2. sıra", "b: 5. → 9. sıra", "d: 30. sıra", "e: dün 50."]:
        assert parca in tel, (parca, tel)
    assert md.startswith("# GOLCIA akşam raporu — 13.12.2026") and "| 2. | 10. 🟢+8 | a | X |" in md
    assert "| 9. | 5. 🔴−4 | b | X |" in md and "| 30. | 🆕 yoktuk | d | X |" in md and md.rstrip().endswith("f")
    tel, md = aksam_rapor(sorg, {}, bug_a, None, "13.12.2026")  # ilk ölçüm
    assert "İlk kayıt alındı" in tel and "Dünden bugüne" not in tel and "dün" not in tel.split("SIRASI")[1], tel
    assert "Yeni değerlendirme yok." in aksam_rapor(sorg, dun_a, bug_a, [], "x")[0]
    assert urun_kisa("Mega Pack V Mikrodalgaya ve Buzluğa Uygun 20'li Saklama Kabı Seti 9,7 lt") == "Mega Pack V Mikrodalgaya ve…"
    print("kontrol tamam")


if __name__ == "__main__":
    if "--kontrol" in sys.argv:
        _kontrol()
    elif "--arama" in sys.argv:
        arama_main()
    else:
        main()
