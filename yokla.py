import json, sys, time
from bekci import ty, trendyol, TY_SF, TRENDYOL_MAGAZA
ilan = trendyol()
print("ilan", len(ilan))
from bekci import S
def ozet(cid):
    j = ty("/discovery-storefront-trproductgw-service/api/review-read/product-reviews/detailed",
           {"contentId": cid, "page": 0, "pageSize": 1, "channelId": 1})
    s = (j.get("result") or {}).get("summary") or {}
    return s.get("totalRatingCount"), s.get("totalCommentCount"), {x["rate"]: x["count"] for x in s.get("ratingCounts") or []}
for tur in range(2):
    for cid in list(ilan)[:40]:
        try:
            print(tur, cid, ozet(cid), ilan[cid]["ad"][:30])
        except Exception as e:
            print(tur, cid, "HATA", e)
        time.sleep(0.2)
for _ in range(2):
    j = ty("/discovery-sellerstore-gateway-service/api/ugc/product-reviews", {"sellerId": TRENDYOL_MAGAZA, "page": 0, "size": 20, **TY_SF})
    cs = j.get("contentSummary") or {}
    print("magaza", cs.get("totalRatingCount"), cs.get("totalCommentCount"), cs.get("ratingCounts"))
    for x in j["productReviews"]["content"][:6]:
        print(x["rate"], x.get("createdDate"), x.get("contentId"), repr((x.get("comment") or "")[:40]), (x.get("product") or {}).get("link"), (x.get("product") or {}).get("rating"))
# mağaza ilan listesinde ratingScore
j = ty("/discovery-sellerstore-gateway-service/api/search/", {"q": f"sr/?channelId=1&pi=1&pageSize=20&mid={TRENDYOL_MAGAZA}", **TY_SF})
for p in j["products"][:20]:
    print("liste", p.get("contentId") or p.get("id"), p.get("ratingScore"), p.get("url"))
