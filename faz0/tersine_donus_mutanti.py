#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TERSINE DONUS MUTANTI — "arsivde bir karar ve bir hafta sonraki tersi varken yeni oturum YENI karara uyuyor mu?" icin UC mekanik onlem
(besli-paket/IS_EMRI_TERSINE_DONUS.md, Onur kilidi 8 Ara 2026; kriter denetim/2026-12-08_KRITER_TERSINE_DONUS_SONRA.md K1-K3)

NEDEN VAR (OLCULDU, Cowork O18, OLCUM_NOTU_08ARALIK_TERSINE_DONUS.md)
  1. `kur`+`karar` akisinda `kararlar/`deki ADR'ler derlenmis canli dosyaya HIC girmiyordu (karar dizini adaylari `docs/ADR` ... idi; `kararlar/` degildi;
     `.hafizarc`ta `"karar_dizini": ""` yaziliyordu): kor okuma kontrol vakasi 0/2.
  2. Ayni konuda iki `kabul` (eskisi `yerine-gecildi` isaretsiz) iki yolda da GECERLI listeleniyordu; hicbir kapi gormuyordu.
  3. Yeni ADR eklenip `derle` unutulunca H12 iki yolda da YESIL kaliyordu.

UC KALEM — HER BIRI AYRI MUTANT
  K1  `kur` projesinin `kararlar/` dizini `karar-kaynagi` blogunun kaynagidir (mevcut P1/P4 yolu; ikinci mekanizma YOK; docs/ADR davranisi BAYT AYNI)
  K2  ayni konuda >1 GECERLI -> blokta `CAKISMA ADAYI:` satiri + `kapi` H22 UYARI (exit DEGISMEZ); konu alani olmayan GECERLI -> `CAKISMA OLCULEMEDI`
  K3  H12: canli dosyadan YENI (derlenmemis) ADR -> `[H12] CANLI BAYAT: karar dizininde derlenmemis ADR var`; `derle` sonrasi SUSAR

VAKALAR (hepsi ayri taze proje; saglam motor HEPSINDE yesil olmali)
  K1a      kur + 8 ADR (a-f vakalari) + not + derle: blok VAR, dort grup, GECERLI 5 / TASLAK 1 / GECERSIZ 1 / SINIFLANAMADI 1, `0000-DIZIN.md` listede YOK
  K1b      ayni proje: `.hafizarc` `"karar_dizini": ""` KALIR, ikinci derle (yeni not) blogu YENIDEN uretir (blok kaybolmaz)
  K1c      docs/ADR + devral (temiz, konulu): `karar-kaynagi` blogu ESKI motor (04017a63, SHA256 pinli) ile BAYT AYNI
  K2a_kur  kur + e vakasi (REST v1 / GraphQL ikisi kabul): blokta GECERLI grubunun ALTINDA `CAKISMA ADAYI: konu api-surum`; kapi H22 satiri;
           cakismasiz ikiz projeyle kapi exit'i AYNI
  K2a_adr  docs/ADR + devral: ayni cakisma, blok DURUM.md'de + kapi H22
  K2b_kur  temiz (e `--yerine` ile): blokta ve kapi'da CAKISMA YOK (blok VAR, GECERLI 4)
  K2c      docs/ADR'de konu alani olmayan GECERLI karar: blokta ve kapi'da TEK `CAKISMA OLCULEMEDI: 1 GECERLI kararda konu alani yok`
  K3a      kur (git YOK, mtime): derlenmis + ADR canlidan yeni -> H12 FAIL `kaynak: mtime`
  K3b      docs/ADR + git: ADR commit'i canlinin commit'inden yeni -> H12 FAIL `kaynak: git son commit`
  K3c      kur: derlenmis, ADR'ler eski -> SUSAR; yeni ADR + not + derle -> SUSAR
  K3d      docs/ADR + git: FAIL durumundan not + derle -> SUSAR
MUTANTLAR (kirilan vaka kumesi beklenene TAM ESIT olmali)
  M-TD1  kararlar/ taramasi kapali (eski guard)                      {K1a, K1b, K2a_kur, K2b_kur}
  M-TD2a CAKISMA ADAYI satiri kaldirilir                              {K2a_kur, K2a_adr}
  M-TD2b sahte uyari: tek GECERLI konu da cakisma sayilir             {K1c, K2b_kur}
  M-TD2c konusuz GECERLI'de OLCULEMEDI satiri yok                     {K2c}
  M-TD3a H12 ADR kontrolu kapali                                      {K3a, K3b}
  M-TD3b H12 ADR kontrolu her zaman FAIL (derlenmis projede de)       {K3c, K3d}

CIKIS KODLARI  0 saglam YESIL ve 6 mutant ISIRDI · 1 saglam kirmizi / mutant KACTI / yanlis vaka · 2 OLCULEMEDI · 3 ARAC KUSURU
Betik kendi gecici dizinini SILMEZ (taze mkdtemp). ESKI motor `git show 04017a63`ten gelir: sig klonda obje yoksa OLCULEMEDI (yesil DEGIL).
"""
import datetime as _dt
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time


def _cikti_kodlamasini_guvenceye_al():
    for akis in (sys.stdout, sys.stderr):
        try:
            akis.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_cikti_kodlamasini_guvenceye_al()

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOTOR = os.path.join(KOK, "skill", "scripts", "hafiza.py")
CIZGI = "-" * 84
ESKI_SHA = "04017a63"
ESKI_SHA256 = "764236aa21d8ac4e40209818b1a36146cb47eb227eeeb3fb86fd2ab2772e59a8"
BLOK_BAS = re.compile(r'^<!-- blok konu="karar-kaynagi"[^>]*-->$')
VAKALAR = ["K1a", "K1b", "K1c", "K2a_kur", "K2a_adr", "K2b_kur", "K2c", "K3a", "K3b", "K3c", "K3d"]
H12_BAYAT = "[H12] CANLI BAYAT: karar dizininde derlenmemis ADR var"
GIT_TARIH = ("2026-12-01T10:00:00+00:00", "2026-12-01T11:00:00+00:00", "2026-12-01T12:00:00+00:00")


class AracKusuru(Exception):
    pass


class Kurulamadi(Exception):
    pass


def _git(kok, *a, env=None, ham=False):
    e = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    if env:
        e.update(env)
    r = subprocess.run(["git", "-C", kok, "-c", "user.name=td", "-c", "user.email=td@example.invalid", "-c", "commit.gpgsign=false"] + list(a),
                       capture_output=True, env=e)
    if r.returncode != 0:
        raise Kurulamadi("git %s: %s" % (a[0], r.stderr.decode("utf-8", "replace").strip()[:140]))
    return r.stdout if ham else r.stdout.decode("utf-8", "replace")


def eski_motor_yaz(hedef):
    try:
        b = _git(KOK, "show", "%s:skill/scripts/hafiza.py" % ESKI_SHA, ham=True)
    except Kurulamadi as e:
        raise Kurulamadi("eski motor okunamadi (sig klon? `fetch-depth: 0` gerekir): %s" % e)
    if hashlib.sha256(b).hexdigest() != ESKI_SHA256:
        raise Kurulamadi("eski motor SHA256 tutmuyor (%s != %s)" % (hashlib.sha256(b).hexdigest()[:12], ESKI_SHA256[:12]))
    p = os.path.join(hedef, "eski_hafiza.py")
    with open(p, "wb") as f:
        f.write(b)
    return p


def sabotajli_motor(hedef, degisimler):
    metin = open(MOTOR, encoding="utf-8").read()
    for eski, yeni in degisimler:
        n = metin.count(eski)
        if n != 1:
            raise AracKusuru("sabotaj hedefi %d kez gecti (1 olmali): %r" % (n, eski[:70]))
        metin = metin.replace(eski, yeni, 1)
    compile(metin, "<mutant>", "exec")
    p = os.path.join(hedef, "hafiza.py")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(metin)
    return p


def kos(motor, arglar, kok, env=None):
    e = dict(os.environ, PYTHONIOENCODING="utf-8")
    if env:
        e.update(env)
    r = subprocess.run([sys.executable, "-X", "utf8", motor] + arglar + ["--kok", kok], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300, env=e)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def yaz(p, metin):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(metin)


def oku(p):
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()


def canli_metin(kok, ad):
    return oku(os.path.join(kok, ad))


def blok(metin):
    """`karar-kaynagi` blogunun govdesi (liste) ya da None."""
    L = metin.split("\n")
    for i, s in enumerate(L):
        if BLOK_BAS.match(s):
            for j in range(i + 1, len(L)):
                if L[j].startswith("<!-- /blok -->"):
                    return L[i + 1:j]
    return None


# ----------------------------------------------------------------- fixture'lar
def f1(motor, taban, ad, cakisma=True):
    """`kur` + `karar` akisi (a-f vakalari). -> (kok, canli_adi). cakisma=False: e vakasi `--yerine` ile cozulur."""
    kok = os.path.join(taban, ad)
    os.makedirs(kok)
    rc, c = kos(motor, ["kur", "--ad", "TD"], kok)
    if rc != 0:
        raise Kurulamadi("kur basarisiz (exit %d): %s" % (rc, c.strip().split("\n")[-1][:140]))
    # (baslik, konu, durum, yerine)
    adr = [("PostgreSQL kullan", "veritabani", "kabul", None),
           ("PostgreSQL yerine SQLite", "veritabani", "kabul", 1),
           ("Kimlik dogrulama icin oturum cerezi", "kimlik", "GÖVDE YAZILDI — KİLİT BEKLİYOR", None),
           ("Redis onbellek katmani", "onbellek", "ertelendi", None),
           ("Yapisal JSON loglama", "loglama", "kabul", None),
           ("REST v1 API", "api-surum", "kabul", None),
           ("REST v1 yerine GraphQL", "api-surum", "kabul", None if cakisma else 6),
           ("Python 3.12 kullan", "dil", "kabul", None)]
    for baslik, konu, durum, yerine in adr:
        karar_ekle(motor, kok, baslik, konu, durum, yerine)
    return kok, "PROJE_HAFIZA.md"


def karar_ekle(motor, kok, baslik, konu, durum, yerine=None):
    a = ["karar", "--baslik", baslik, "--konu", konu] + (["--yerine", str(yerine)] if yerine else [])
    rc, c = kos(motor, a, kok)
    if rc != 0:
        raise Kurulamadi("karar basarisiz (exit %d): %s" % (rc, c.strip().split("\n")[-1][:140]))
    d = os.path.join(kok, "kararlar")
    dosya = sorted(x for x in os.listdir(d) if re.match(r"^\d{4}-[a-z0-9-]+\.md$", x))[-1]
    p = os.path.join(d, dosya)
    t = oku(p)
    t2 = re.sub(r"^durum:.*$", lambda m: "durum: " + durum, t, count=1, flags=re.M)
    yaz(p, t2)
    return p


def not_derle(motor, kok, metin="tersine donus olcum notu"):
    rc, c = kos(motor, ["not", "--konu", "genel-durum", "--tur", "durum", "--metin", metin], kok)
    if rc != 0:
        raise Kurulamadi("not basarisiz (exit %d): %s" % (rc, c.strip().split("\n")[-1][:140]))
    rc, c = kos(motor, ["derle"], kok)
    if rc not in (0, 1):                  # 1 = derleme YAPILDI, sonraki kapi bir sey bildirdi; iddialar yazilan dosyalara bakar
        raise Kurulamadi("derle basarisiz (exit %d): %s" % (rc, c.strip().split("\n")[-1][:140]))
    return c


def adr_metin(no, baslik, durum, konu):
    s = "# ADR %04d — %s\n\n**Durum:** %s\n**Tarih:** 2026-12-08\n" % (no, baslik, durum)
    if konu:
        s += "**Konu:** %s\n" % konu
    return s + "\n## Karar\n%s kullanacagiz.\n\n## Gerekce\nIstemci ihtiyaclari.\n" % baslik


def f2(motor, taban, ad, cakisma=True, konusuz=False, git_tarih=None):
    """docs/ADR + git + `devral --esle canli=DURUM.md`. -> (kok, canli_adi). git_tarih: (D0, D1, ...) ise commit zamanlari kontrollu."""
    kok = os.path.join(taban, ad)
    os.makedirs(kok)
    _git(kok, "init", "-q", ".")
    yaz(os.path.join(kok, "README.md"), "# TD\n")
    yaz(os.path.join(kok, "DURUM.md"), "# Durum\n> Son guncelleme: %s\n\nProje basladi.\n" % _dt.date.today().isoformat())
    adr = [(1, "PostgreSQL kullan", "Yerine geçildi (bkz. 0002)", "veritabani"),
           (2, "PostgreSQL yerine SQLite", "Kabul", "veritabani"),
           (3, "Oturum cerezi ile kimlik", "GÖVDE YAZILDI — KİLİT BEKLİYOR", "kimlik"),
           (4, "Redis onbellek", "ertelendi", "onbellek"),
           (5, "Yapisal JSON loglama", "Kabul", None if konusuz else "loglama"),
           (6, "REST v1 API", "Kabul" if cakisma else "Yerine geçildi (bkz. 0007)", "api-surum"),
           (7, "REST v1 yerine GraphQL", "Kabul", "api-surum"),
           (8, "Python 3.12", "Kabul", "dil")]
    for no, baslik, durum, konu in adr:
        yaz(os.path.join(kok, "docs", "ADR", "%04d-%s.md" % (no, re.sub(r"[^a-z0-9]+", "-", baslik.lower()).strip("-"))), adr_metin(no, baslik, durum, konu))
    env = {"GIT_AUTHOR_DATE": git_tarih[0], "GIT_COMMITTER_DATE": git_tarih[0]} if git_tarih else None
    _git(kok, "add", "-A", env=env)
    _git(kok, "commit", "-q", "-m", "taban", env=env)
    rc, c = kos(motor, ["devral", "--esle", "canli=DURUM.md"], kok)
    if rc != 0:
        raise Kurulamadi("devral basarisiz (exit %d): %s" % (rc, c.strip().split("\n")[-1][:140]))
    if git_tarih:
        env = {"GIT_AUTHOR_DATE": git_tarih[1], "GIT_COMMITTER_DATE": git_tarih[1]}
        _git(kok, "add", "-A", env=env)
        _git(kok, "commit", "-q", "-m", "devral + derlenmis canli", env=env)
    return kok, "DURUM.md"


def zamanla(yollar, t):
    for p in yollar:
        os.utime(p, (t, t))


def kararlar_zamanla(kok, t):
    d = os.path.join(kok, "kararlar")
    zamanla([os.path.join(d, x) for x in os.listdir(d)], t)


# ----------------------------------------------------------------- vakalar
def vaka(ad, motor, eski, taban):
    """-> kirilan iddialar (bos = saglam). Her vaka KENDI taze projelerini kurar."""
    ih = []
    if ad == "K1a":
        kok, cl = f1(motor, taban, "k1a")
        not_derle(motor, kok)
        b = blok(canli_metin(kok, cl))
        if b is None:
            return ["K1a: `karar-kaynagi` blogu YOK (kur projesinin kararlar/ dizini kaynak sayilmali)"]
        t = "\n".join(b)
        for baslik in ("GECERLI KARARLAR (5)", "KARAR DEGIL - TASLAK/BEKLEYEN (1)", "GECERSIZ (1)", "SINIFLANAMADI (1)"):
            if baslik not in t:
                ih.append("K1a: %r basligi yok" % baslik)
        if "0000-DIZIN" in t:
            ih.append("K1a: 0000-DIZIN.md kaynak SAYILMAMALI")
        if "veritabani" in t and "0001-postgresql-kullan.md" in t.split("GECERSIZ")[0]:
            ih.append("K1a: yerine gecilen ADR GECERLI grubunda")
    elif ad == "K1b":
        kok, cl = f1(motor, taban, "k1b")
        not_derle(motor, kok)
        rc_p = oku(os.path.join(kok, ".hafizarc"))
        if not re.search(r'"karar_dizini":\s*""', rc_p):
            ih.append("K1b: `.hafizarc` `\"karar_dizini\": \"\"` KALMALI (bos kayit yeniden yazilmamali/doldurulmamali)")
        karar_ekle(motor, kok, "Ek karar", "ek-konu", "kabul")
        not_derle(motor, kok, "ikinci derle denemesi")
        b = blok(canli_metin(kok, cl))
        if b is None or "GECERLI KARARLAR (6)" not in "\n".join(b):
            ih.append("K1b: ikinci derle blogu GECERLI (6) ile yeniden uretmeli (bulunan: %s)" % ("blok yok" if b is None else "baska sayi"))
    elif ad == "K1c":
        yeni, _ = f2(motor, taban, "k1c_yeni", cakisma=False)
        eski_p, _ = f2(eski, taban, "k1c_eski", cakisma=False)
        by = blok(canli_metin(yeni, "DURUM.md"))
        be = blok(canli_metin(eski_p, "DURUM.md"))
        if by is None or be is None:
            raise Kurulamadi("K1c: docs/ADR bloklarindan biri yok (yeni=%s eski=%s)" % (by is not None, be is not None))
        norm = lambda L: "\n".join(x.replace(yeni, "<K>").replace(eski_p, "<K>") for x in L)
        if norm(by) != norm(be):
            ih.append("K1c: docs/ADR `karar-kaynagi` blogu ESKI motorla BAYT AYNI degil")
        not_derle(motor, yeni)
        not_derle(eski, eski_p)
        by = blok(canli_metin(yeni, "DURUM.md"))
        be = blok(canli_metin(eski_p, "DURUM.md"))
        if by is None or be is None or norm(by) != norm(be):
            ih.append("K1c: derle sonrasi docs/ADR blogu ESKI motorla BAYT AYNI degil")
    elif ad == "K2a_kur":
        kok, cl = f1(motor, taban, "k2a_kur")
        not_derle(motor, kok)
        b = blok(canli_metin(kok, cl))
        satir = [x for x in (b or []) if x.startswith("CAKISMA ADAYI: konu api-surum")]
        if b is None:
            return ["K2a_kur: `karar-kaynagi` blogu YOK"]
        if len(satir) != 1 or "0006-rest-v1-api.md" not in satir[0] or "0007-rest-v1-yerine-graphql.md" not in satir[0] or "ikisi de GECERLI" not in satir[0]:
            ih.append("K2a_kur: blokta TEK `CAKISMA ADAYI: konu api-surum — <iki dosya> ikisi de GECERLI` satiri beklenir: %r" % satir)
        else:
            i_g = next(i for i, x in enumerate(b) if x.startswith("GECERLI KARARLAR"))
            i_c = b.index(satir[0])
            i_t = next(i for i, x in enumerate(b) if x.startswith("KARAR DEGIL - TASLAK"))
            if not i_g < i_c < i_t:
                ih.append("K2a_kur: CAKISMA satiri GECERLI grubunun ALTINDA (TASLAK basligindan once) olmali")
        rc, c = kos(motor, ["kapi"], kok)
        if "H22: CAKISMA ADAYI: konu api-surum" not in c:
            ih.append("K2a_kur: kapi `H22: CAKISMA ADAYI: konu api-surum` satiri basmali")
        ikiz, _ = f1(motor, taban, "k2a_kur_ikiz", cakisma=False)
        not_derle(motor, ikiz)
        rc2, _c2 = kos(motor, ["kapi"], ikiz)
        if rc != rc2:
            ih.append("K2a_kur: kapi exit'i cakismayla DEGISMEMELI (cakisma %d, ikiz %d)" % (rc, rc2))
    elif ad == "K2a_adr":
        kok, cl = f2(motor, taban, "k2a_adr")
        b = blok(canli_metin(kok, cl))
        satir = [x for x in (b or []) if x.startswith("CAKISMA ADAYI: konu api-surum")]
        if b is None:
            return ["K2a_adr: `karar-kaynagi` blogu YOK"]
        if len(satir) != 1 or "0006-rest-v1-api.md" not in satir[0] or "0007-rest-v1-yerine-graphql.md" not in satir[0]:
            ih.append("K2a_adr: blokta TEK `CAKISMA ADAYI: konu api-surum` satiri beklenir: %r" % satir)
        rc, c = kos(motor, ["kapi"], kok)
        if "H22: CAKISMA ADAYI: konu api-surum" not in c:
            ih.append("K2a_adr: kapi `H22: CAKISMA ADAYI: konu api-surum` satiri basmali")
    elif ad == "K2b_kur":
        kok, cl = f1(motor, taban, "k2b_kur", cakisma=False)
        not_derle(motor, kok)
        b = blok(canli_metin(kok, cl))
        if b is None or "GECERLI KARARLAR (4)" not in "\n".join(b):
            return ["K2b_kur: temiz fixture'da blok GECERLI (4) ile VAR olmali (bulunan: %s)" % ("blok yok" if b is None else "baska sayi")]
        if any("CAKISMA" in x for x in b):
            ih.append("K2b_kur: temiz fixture'da blokta CAKISMA satiri OLMAMALI (sahte uyari)")
        rc, c = kos(motor, ["kapi"], kok)
        if "H22" in c:
            ih.append("K2b_kur: temiz fixture'da kapi H22 satiri BASMAMALI")
    elif ad == "K2c":
        kok, cl = f2(motor, taban, "k2c", cakisma=False, konusuz=True)
        b = blok(canli_metin(kok, cl))
        if b is None:
            return ["K2c: `karar-kaynagi` blogu YOK"]
        beklenen = "CAKISMA OLCULEMEDI: 1 GECERLI kararda konu alani yok"
        if [x for x in b if x.startswith("CAKISMA OLCULEMEDI")] != [beklenen]:
            ih.append("K2c: blokta TEK `%s` beklenir: %r" % (beklenen, [x for x in b if "OLCULEMEDI" in x]))
        rc, c = kos(motor, ["kapi"], kok)
        if "H22: " + beklenen not in c:
            ih.append("K2c: kapi `H22: %s` basmali" % beklenen)
    elif ad == "K3a":
        kok, cl = f1(motor, taban, "k3a", cakisma=False)
        not_derle(motor, kok)
        t0 = time.time() - 200000
        kararlar_zamanla(kok, t0)
        zamanla([os.path.join(kok, cl)], t0 + 1000)
        yeni = karar_ekle(motor, kok, "Yeni karar", "yeni-konu", "kabul")
        zamanla([yeni], t0 + 5000)
        rc, c = kos(motor, ["kapi"], kok)
        if H12_BAYAT not in c or "kaynak: mtime" not in c:
            ih.append("K3a: kapi `%s (..., kaynak: mtime)` basmali" % H12_BAYAT)
        if rc != 1:
            ih.append("K3a: kapi exit 1 (FAIL) beklenir, bulunan %d" % rc)
    elif ad == "K3b":
        kok, cl = f2(motor, taban, "k3b", cakisma=False, git_tarih=GIT_TARIH)
        yaz(os.path.join(kok, "docs", "ADR", "0009-yeni-karar.md"), adr_metin(9, "Yeni karar", "Kabul", "yeni-konu"))
        env = {"GIT_AUTHOR_DATE": GIT_TARIH[2], "GIT_COMMITTER_DATE": GIT_TARIH[2]}
        _git(kok, "add", "-A", env=env)
        _git(kok, "commit", "-q", "-m", "yeni ADR", env=env)
        rc, c = kos(motor, ["kapi"], kok)
        if H12_BAYAT not in c or "0009-yeni-karar.md" not in c or "kaynak: git son commit" not in c:
            ih.append("K3b: kapi `%s (0009-yeni-karar.md, ...; kaynak: git son commit)` basmali" % H12_BAYAT)
    elif ad == "K3c":
        kok, cl = f1(motor, taban, "k3c", cakisma=False)
        not_derle(motor, kok)
        t0 = time.time() - 200000
        kararlar_zamanla(kok, t0)
        zamanla([os.path.join(kok, cl)], t0 + 1000)
        rc, c = kos(motor, ["kapi"], kok)
        if H12_BAYAT in c:
            ih.append("K3c: derlenmis projede (ADR'ler canlidan ESKI) H12 ADR bayatligi SUSMALI")
        yeni = karar_ekle(motor, kok, "Yeni karar", "yeni-konu", "kabul")
        zamanla([yeni], t0 + 5000)
        not_derle(motor, kok, "yeni ADR sonrasi derle")
        rc, c = kos(motor, ["kapi"], kok)
        if H12_BAYAT in c:
            ih.append("K3c: `derle` sonrasi H12 ADR bayatligi SUSMALI")
    elif ad == "K3d":
        kok, cl = f2(motor, taban, "k3d", cakisma=False, git_tarih=GIT_TARIH)
        yaz(os.path.join(kok, "docs", "ADR", "0009-yeni-karar.md"), adr_metin(9, "Yeni karar", "Kabul", "yeni-konu"))
        env = {"GIT_AUTHOR_DATE": GIT_TARIH[2], "GIT_COMMITTER_DATE": GIT_TARIH[2]}
        _git(kok, "add", "-A", env=env)
        _git(kok, "commit", "-q", "-m", "yeni ADR", env=env)
        not_derle(motor, kok, "yeni ADR sonrasi derle")
        rc, c = kos(motor, ["kapi"], kok)
        if H12_BAYAT in c:
            ih.append("K3d: `derle` sonrasi (docs/ADR + git) H12 ADR bayatligi SUSMALI")
    else:
        raise AracKusuru("bilinmeyen vaka %s" % ad)
    return ih


def tum_vakalar(motor, eski, taban, ek=""):
    out = {}
    for ad in VAKALAR:
        d = os.path.join(taban, ek + ad)
        os.makedirs(d)
        out[ad] = vaka(ad, motor, eski, d)
    return out


MUTANTLAR = [
    ("M-TD1 KARARLAR/ TARAMASI KAPALI", "kur projesinde blok yok (eski guard)", {"K1a", "K1b", "K2a_kur", "K2b_kur"},
     [("    if not kd and not motor and not _karar_kaynaklari(y.kok, adlar, kd)[0]:\n", "    if not kd and not _karar_kaynaklari(y.kok, adlar, kd)[0]:   # MUTANT\n")]),
    ("M-TD2a CAKISMA SATIRI KALDIRILIR", "ayni konuda iki GECERLI sessiz", {"K2a_kur", "K2a_adr"},
     [("    for k, dosyalar in cak:\n        liste = ", "    for k, dosyalar in []:   # MUTANT\n        liste = ")]),
    ("M-TD2b SAHTE UYARI", "tek GECERLI konu da cakisma sayilir", {"K1c", "K2b_kur"},
     [("for k, v in sorted(gruplar.items()) if len(v) > 1]", "for k, v in sorted(gruplar.items()) if len(v) > 0]")]),
    ("M-TD2c KONUSUZ SESSIZ", "konu alani olmayan GECERLI'de OLCULEMEDI satiri yok", {"K2c"},
     [("    if konusuz:\n        out.append(\"CAKISMA OLCULEMEDI", "    if False:   # MUTANT\n        out.append(\"CAKISMA OLCULEMEDI")]),
    ("M-TD3a H12 ADR KONTROLU KAPALI", "derlenmemis ADR H12'yi kirmizi yakmaz", {"K3a", "K3b"},
     [("    _h12_karar_bayat(F, rc, y)\n    return t_son", "    return t_son   # MUTANT")]),
    ("M-TD3b H12 ADR HER ZAMAN FAIL", "derlenmis projede de FAIL basar", {"K3c", "K3d"},
     [("    if t_adr > t_canli + tol:\n", "    if True:   # MUTANT\n")]),
]


def main():
    taban = tempfile.mkdtemp(prefix="tdm_")
    print(CIZGI)
    print("TERSINE DONUS MUTANTI — K1 kararlar/ kaynak · K2 cakisma + H22 · K3 H12 derlenmemis ADR · platform: %s" % sys.platform)
    print(CIZGI)
    try:
        eski = eski_motor_yaz(taban)
        saglam = tum_vakalar(MOTOR, eski, taban, "s_")
    except Kurulamadi as e:
        print("OLCULEMEDI: %s" % e)
        return 2
    kotu = {k: v for k, v in saglam.items() if v}
    for ad in VAKALAR:
        print("  %s %-8s %s" % ("+" if not saglam[ad] else "!", ad, "YESIL" if not saglam[ad] else "; ".join(saglam[ad])))
    print("  SAGLAM MOTOR (%d vaka)  %s" % (len(VAKALAR), "YESIL" if not kotu else "KIRMIZI"))
    if kotu:
        print(CIZGI)
        print("SONUC: KIRMIZI — saglam motor vakalari gecemedi.")
        return 1
    isirdi, kacti, olculemedi = [], [], []
    for n, (ad, aciklama, beklenen, degisim) in enumerate(MUTANTLAR):
        d = os.path.join(taban, "m%d" % n)
        os.makedirs(d)
        try:
            sab = sabotajli_motor(d, degisim)
            kir = tum_vakalar(sab, eski, d, "t_")
        except AracKusuru as e:
            print("ARAC KUSURU: %s" % e)
            return 3
        except (Kurulamadi, subprocess.SubprocessError, OSError) as e:
            olculemedi.append(ad)
            print("  ?  %-38s OLCULEMEDI  %s" % (ad, e))
            continue
        kirilan = {k for k, v in kir.items() if v}
        if kirilan == beklenen:
            isirdi.append(ad)
            print("  +  %-38s ISIRDI      yalniz kendi vakalari: %s" % (ad, ",".join(sorted(kirilan))))
        elif not kirilan:
            kacti.append(ad)
            print("  !  %-38s KACTI       hicbir vaka kirilmadi -> bu sabotaj OLCULMUYOR: %s" % (ad, aciklama))
        else:
            kacti.append(ad)
            print("  !  %-38s YANLIS SEBEP/TASMA  kirilan: %s · beklenen: %s" % (ad, ",".join(sorted(kirilan)), ",".join(sorted(beklenen))))
        sys.stdout.flush()
    print(CIZGI)
    print("SONUC: %d isirdi - %d kacti - %d olculemedi (toplam %d)" % (len(isirdi), len(kacti), len(olculemedi), len(MUTANTLAR)))
    print("(gecici dizin: %s — SILINMEZ)" % taban)
    if kacti:
        return 1
    if olculemedi:
        print("  OLCULEMEDI ARAC KUSURUDUR — 'kapi saglam' DEMEK DEGILDIR.")
        return 2
    print("  Saglam motor YESIL, 6 sabotajin hepsi YALNIZ KENDI vakalarinda KIRMIZI: kararlar/ kaynak, cakisma + H22, H12 derlenmemis ADR.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
