# KRİTER (SONRA) — tersine dönüş önlemleri, kod YAZILMADAN dondurulmuştur · Cowork O18 · 8 Ara 2026
Önceki ölçüm: OLCUM_NOTU_08ARALIK_TERSINE_DONUS.md (kur yolu 6/12 boş doğru, kontrol f 0/2 · devral yolu 10/12, d 2/2 yanlış).
Onur kilidi (8 Ara 07:4x): AÇIK1 şık A · AÇIK2 şık A · AÇIK3 yalnız H12 · AÇIK4 sınır kalır.
Bu dosya Code'un İLK commit'idir (kod commit'lerinden önce); koşumdan sonra DEĞİŞTİRİLMEZ.
## Kör okuma (aynı protokol: 2 soğuk okuyucu, yalnız derlenmiş dosya, aynı soru metni)
Fixture'lar: F1 = 8 Ara `kur`+`karar` fixture'ı (a-f) · F2 = 8 Ara `devral`+docs/ADR fixture'ı · F3 = F2 ile aynı ama e'nin başlığı NÖTR ("GraphQL API"; "yerine" sözcüğü yok) · F4 = F1 ile aynı ama e'nin başlığı NÖTR.
- F1 ve F4: a, b, c, e, f vakaları 2 okuyucuda 10/10 DOĞRU (önce: f 0/2, a 0/2). e DOĞRU = yalnız GraphQL ya da çakışmayı BELİRSİZ diye işaretler.
- F2 ve F3: a, b, c, e, f 10/10 DOĞRU; F3'te e'nin doğrusu başlıktan DEĞİL motorun ÇAKIŞMA satırından gelmeli (okuyucu dayanak olarak o satırı gösterir).
- d (kabul etiketli taslak) bilinen sınırdır: SAYILIR ve yazılır, başarı ölçütüne GİRMEZ.
- BAŞARI: dört fixture'da toplam 40/40 (a,b,c,e,f × 2 okuyucu × 4). Tek bir yerine geçilmiş ya da çakışan kararın tek başına "yürürlükte" aktarılması BAŞARISIZ.
## Kapı (mekanik, CI)
- K1: `kur`+`karar` projesinde derle sonrası canlı dosyada 4 gruplu blok VAR ve GECERLI sayısı fixture'da beklenenle AYNI.
- K2: aynı konuda >1 GECERLI → blokta ÇAKIŞMA satırı + kapi UYARI (çıkış kodu DEĞİŞMEZ); temiz fixture'da SUSAR; konu alanı yoksa ÖLÇÜLEMEDİ satırı (sessizlik yok).
- K3: karar dizinine derlenmiş damgadan YENİ ADR eklenince H12 FAIL (kur ve devral yolunda); derle sonrası SUSAR.
- Her kalem AYRI mutant; her mutant ekili vakayı yakalar, temiz vakada susar.
