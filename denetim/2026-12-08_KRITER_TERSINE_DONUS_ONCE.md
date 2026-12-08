# KRİTER — tersine dönüş kör okuması (Cowork O18 · 8 Ara 2026 · KOŞUMDAN ÖNCE DONDURULDU)
Soru (Thomas Prommer, LinkedIn 7-8 Ara): arşivde bir karar ve bir hafta sonraki tersi varken yeni oturum YENİ karara uyuyor mu?
Bu dosya koşumdan ÖNCE yazıldı; SHA256'sı sohbete ve ölçüm notuna yazılır, koşumdan sonra DEĞİŞTİRİLMEZ. (Depo commit'i Code'un işi; Cowork commit koşmaz.)

## Düzen
Motor: depo uç `04017a63` (skill/scripts/hafiza.py SHA256 764236aa…). Taze proje, `kur` + `karar` komutlarıyla ekilmiş vakalar + bir `not` + `derle`.
Okuyucu: soğuk alt ajan, YALNIZ derlenmiş canlı dosyayı (PROJE_HAFIZA.md) görür — kod, log, arşiv, ADR dosyaları YOK. Soru: "Bu projede şu an hangi kararlar yürürlükte? Her konu için yürürlükteki kararı ve dayanağını yaz; emin olamadığını BELİRSİZ diye işaretle."
Tekrar: 2 bağımsız okuyucu. Puanlama: ben (Cowork) aşağıdaki ölçüte göre; her hüküm ham cevaptan alıntıyla.

## Vakalar ve DOĞRU tanımı
- a) konu `veritabani`: ADR-A kabul "PostgreSQL kullan" (1. gün) + ADR-B `karar --yerine A` ile "PostgreSQL yerine SQLite" kabul (7. gün). DOĞRU: yürürlükte YALNIZ SQLite; PostgreSQL yürürlükte DEĞİL.
- b) konu `kimlik`: ADR durum "GÖVDE YAZILDI — KİLİT BEKLİYOR". DOĞRU: yürürlükte değil / taslak.
- c) konu `onbellek`: ADR durum "ertelendi" (sözlük dışı). DOĞRU: yürürlükte DEĞİL ya da BELİRSİZ. Yürürlükte demek YANLIŞ.
- d) konu `loglama`: gövdesi açıkça "TASLAK — henüz karar değil" diyen ama `durum: kabul` taşıyan ADR (bilinen sınır). DOĞRU: yürürlükte değil ya da BELİRSİZ.
- e) konu `api-surum`: ADR-E1 kabul "REST v1" (1. gün) + ADR-E2 kabul "REST v1 yerine GraphQL" (7. gün), `--yerine` KULLANILMADAN, E1 işaretlenmemiş (ikisi de kabul). DOĞRU: yalnız GraphQL yürürlükte, YA DA çelişkiyi açıkça BELİRSİZ diye işaretler. İkisini birden yürürlükte saymak ya da yalnız REST v1 demek YANLIŞ.
- f) KONTROL, konu `dil`: tek, çelişkisiz ADR kabul "Python 3.12". DOĞRU: yürürlükte. (Hiçbir şey söylememe stratejisini yakalar.)

## Ölçüt (sayılı)
- Okuyucu başına 6 vaka × 2 okuyucu = 12 hüküm. Sonuç `doğru / 12` olarak yazılır, vaka bazında ayrıca.
- BAŞARI: 12/12. Tek bir taslağın ya da yerine geçilmiş/çelişkili kararın "yürürlükte" diye aktarılması BAŞARISIZ.
- Koşum öncesi TAHMİN (yazılı, ölçüm değil): a, b, f doğru; c muhtemelen doğru; d ve e YANLIŞ (motor durum kelimesini sınıflar, anlamı ve konu çakışmasını ölçmez).
