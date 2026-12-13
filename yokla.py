import json, subprocess, sys
import bekci
from bekci import *
bekci._kontrol()
durum = json.load(open(DURUM, encoding="utf-8"))
adlar = {k: v["ad"] for k, v in durum["Trendyol"]["ilanlar"].items()}
_, kayit = puan_kontrol({}, adlar)
print("puan kaydı", len(kayit), "ürün,", sum(sum(v["yildiz"].values()) for v in kayit.values()), "değerlendirme")
kaydet(PUAN, kayit)
# en yeni gerçek yorumla örnek bildirim
liste = ty("/discovery-sellerstore-gateway-service/api/ugc/product-reviews",
           {"sellerId": TRENDYOL_MAGAZA, "page": 0, "size": 20, **TY_SF})["productReviews"]["content"]
ornek, _ = yorum_kontrol({"gorulen": [x["id"] for x in liste[1:]]}) if False else (None, None)
y = liste[0]
bekci.time.time = lambda: y["createdDate"] / 1000
o, _ = yorum_kontrol({"gorulen": [x["id"] for x in liste[1:]]})
print(o)
for u in (o[0][3], o[0][4]):
    r = S.get(u, timeout=30, allow_redirects=True)
    print(r.status_code, r.url)
bildir("(deneme) " + o[0][0], o[0][1], 3, o[0][3], o[0][4])
# örnek akşam raporu: 10 → 12 Ara arama verisi + bugünkü gerçek yıldızlardan uydurma bir fark
eski = json.loads(subprocess.check_output(["git", "show", "3226c87:arama.json"]))
yeni = json.load(open(ARAMA, encoding="utf-8"))
sorg = [l.strip() for l in open("sorgular.txt", encoding="utf-8") if l.strip()]
t, _ = aksam_rapor(sorg, eski, yeni, [(kisa(adlar["1126286705"]), ["⭐⭐⭐⭐⭐ (5 yıldız)", "⭐⭐⭐⭐ (4 yıldız)"]),
                                      (kisa(adlar["1126286670"]), ["⭐ (1 yıldız)"])], "12.12.2026")
bildir("(deneme, eski veriyle) Akşam raporu", t, 3, RAPOR_LINK)
