#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hafiza.py — PROJE HAFIZA DUZENI v2 · tasinabilir tek-dosya motor (yalniz Python stdlib)

FELSEFE (uc cumle):
  1. LOG ile DURUM ayridir. Log tam ve append-only'dir; durum kompakt ve turetilmistir.
  2. Hicbir satir SILINMEZ, TASINIR — byte-birebir, beyanla, ve arac kendi kapisini kosar.
  3. "Kaybolmadi" bir iddia degil TEST SONUCUDUR. Kapi olcer; olcemedigini "OLCEMIYORUM" der.

ALT KOMUTLAR
  kur      Bir projeye duzeni kurar (idempotent; var olani BOZMAZ).
  not      gunluk/ altina bir fragman yazar (paralel oturum cakismasi yok).
  derle    Fragmanlari canli hafizaya isler, sonra arsive tasir.
  emekli   Canli hafizadan satir blogunu arsive TASIR (byte-birebir, geri alinabilir).
  karar    Yeni ADR (karar dosyasi) acar; --yerine ile eskisini "yerine gecildi" yapar.
  muhur    Beyan defterlerindeki bilincli degisikligi zincire muhurler (gerekce ZORUNLU).
  kapi     H0..H16 kapilarini kosar. FAIL -> exit 1.
  isir     Kapinin gercekten ISIRDIGINI mutantla kanitlar (kor kapi protokolu).

KOK COZUMU (sessiz varsayim YOK):
  --kok=<dizin>  >  ortam degiskeni HAFIZA_KOK  >  yukari dogru .hafizarc araniyor
  Hicbiri yoksa: HATA (cwd'ye sessizce dusulmez).
"""

import argparse
import datetime as _dt
import errno as _errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading as _threading
import traceback as _tb
import unicodedata

SURUM = "2.5.0-dev"   # Faz A basladi. 2.4.1 DENETLENMIS bir bayt kumesidir (Fable 4.
# tur tam onu olctu); baytlar degistigi anda ayni numarayi tasimak YALAN olur ve
# "aktif surum hangisi" sorusunun iki cevabi olur (H5 doktrini). "-dev" soneki
# bilincli: depo PUBLIC ama YAYIN YOK; numara Faz F bitince "2.5.0" olur.
                  # sonrasi ic denetim: P-1 (H9 yanlis teshis), A-1 (kilit KAPSAMI),
                  # A-2 (cikis kodu sozlesmesi), A-3 (stderr kirik boru)
RC_AD = ".hafizarc"

# ---------------------------------------------------------------- yardimcilar

def duzenli_dosya(p):
    """Yalniz DUZENLI dosya okunur. Dizin/FIFO/soket/kirik link okunmaya kalkisilirsa
    ya ham traceback ya da (FIFO'da) SONSUZA KADAR ASILMA olur — ikisi de kabul edilemez."""
    try:
        st = os.stat(p)                       # link'i izler: kirik link -> OSError
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)

def oku(p):
    # FABLE Y-3: UTF-8 olmayan bir dosya ham UnicodeDecodeError traceback'i uretiyordu.
    # IKINCI TUR (bagimsiz denetim): UnicodeDecodeError TEK basina yetmiyordu —
    # dizin/FIFO/kirik link/izin hatasi hala ham traceback (FIFO'da ASILMA) veriyordu.
    if not duzenli_dosya(p):
        if os.path.isdir(p):
            oldur("DUZENLI DOSYA BEKLENIYORDU, DIZIN BULUNDU: %s" % p)
        oldur("OKUNAMIYOR (duzenli dosya degil ya da erisilemiyor): %s\n"
              "  Dizin, FIFO, soket ya da kirik sembolik link olabilir." % p)
    try:
        with open(p, encoding="utf-8", errors="strict") as f:
            return f.read()
    except UnicodeDecodeError as e:
        oldur("DOSYA UTF-8 DEGIL: %s\n"
              "  Bayt %d cozulemedi (%s).\n"
              "  Bu sistem UTF-8 sarttir (Turkce karakterler icin). Dosyayi UTF-8'e cevir:\n"
              "  Not Defteri > Farkli Kaydet > Kodlama: UTF-8  ·  VS Code > sag alt > Reopen with Encoding."
              % (p, e.start, e.reason))
    except OSError as e:
        oldur("DOSYA OKUNAMADI: %s\n  %s" % (p, e))

# --------------------------------------------------------------- ATOMIK YAZIM
# FAZ B (B4-3). Eskiden `yaz()` dogrudan truncate-write yapiyordu ve IKI kusur
# tasiyordu:
#   (a) Hedef salt-okunur (0444) ise ham PermissionError firliyor, _guvenli_calistir
#       onu "BEKLENMEYEN DURUM — ARAC KUSURU" diye etiketliyordu. Oysa hukum ARAC
#       kusuru DEGIL, dosya sisteminin hukmudur — yol_on_kontrol'un yaptigi ayrimin
#       aynisi. Kullanici arac ICINDEN cikis yolu goremiyordu (B4-3: "kirmizi KALICI").
#   (b) Yazim yarida kesilirse dosya YARIM kaliyordu: ne eski ne yeni.
#
# OLCULEMEDI (bilincli, gizlenmiyor): DIZIN girdisi fsync'LENMEZ. Surec cokmesine
# ve yarim yazima karsi koruma OLCULUR (faz0/fazB_senaryolari.py); ani GUC KESINTISI
# sinifi bu turda OLCULMEDI ve "kapandi" DENMEZ.
#
# HARDLINK: os.replace inode'u degistirir; proje DISINDAKI bir hardlink adi ESKI
# icerikte KALIR. yol_on_kontrol'un uyari metni bu gercege gore yazilmistir —
# metin ile davranis ayrisirsa fazB_senaryolari'nin B-B5 kolu isirir.

_UMASK = os.umask(0)        # MODUL YUKLENIRKEN, hicbir is parcacigi yokken
os.umask(_UMASK)            # ...ve hemen geri konur
_YENI_DOSYA_MODU = 0o666 & ~_UMASK


def _yazma_on_kontrol(p, kod=2):
    """Hedef ve dizini yazilabilir mi? Degilse TEMIZ teshis; ham traceback YOK.

    ROOT NOTU: root icin os.access 0444'te de True doner (POSIX). Bu dal ancak
    root OLMAYAN kullanicida olculebilir — fazB_senaryolari bunu OLCULEMEDI diye
    yazar, "temiz" demez.

    `kod` (besli-paket/IS_EMRI_B4.md, KALEM 2): varsayilan 2 -- yaz()'in HEDEF
    dosya/dizin icin kullandigi "kullanim hatasi" sinifi, DEGISMEDI. `kilit_al`
    kilit DIZININI ayni fonksiyonla sinarken kod=3 verir: kilit ALINAMAMASI
    "arac ise hic BASLAYAMADI" sinifidir (ENOSPC/son-ag ile AYNI sinif), hedef
    dosyaya yazamamaktan (2) AYRIDIR."""
    d = os.path.dirname(p) or "."
    if os.path.lexists(p) and not os.access(p, os.W_OK):
        try:
            mod = oct(stat.S_IMODE(os.stat(p).st_mode))
        except OSError:
            mod = "?"
        oldur("DOSYA SALT-OKUNUR, YAZILAMAZ: %s\n"
              "  Izin: %s. Bu bir ARAC KUSURU DEGIL, dosya sisteminin hukmudur;\n"
              "  arac hicbir seye DOKUNMADI (dosyan oldugu gibi duruyor).\n"
              "  CIKIS YOLU:  chmod u+w %s        (Windows:  attrib -r %s)\n"
              "  Sonra komutu YINELE. Izni zorla asan bir bayrak YOKTUR."
              % (p, mod, p, p), kod)
    if not os.access(d, os.W_OK | os.X_OK):
        oldur("DIZIN YAZILAMAZ: %s\n"
              "  Atomik yazim ayni dizinde gecici bir dosya kurar; bu dizin yazmaya kapali.\n"
              "  Bu bir ARAC KUSURU DEGIL.\n"
              "  CIKIS YOLU:  chmod u+w %s" % (d, d), kod)


def _atomik_yaz(p, s):
    """Ayni dizinde gecici dosya -> fsync -> os.replace. Ya ESKI ya YENI; yarim YOK.

    Gecici dosya HEDEFLE AYNI DIZINDE acilir: os.replace yalniz ayni dosya
    sisteminde atomiktir, /tmp baska bir baglama olabilir."""
    d = os.path.dirname(p) or "."
    mod = _YENI_DOSYA_MODU
    if os.path.lexists(p):
        try:
            mod = stat.S_IMODE(os.stat(p).st_mode)   # IZIN KAYMASI YOK
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".hafiza_yaz_", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(s)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mod)
        os.replace(tmp, p)
        tmp = None
    finally:
        if tmp is not None:
            # ARTIK BIRAKMA: yarim kalan .part dosyasi kapilara yem olur.
            try:
                os.unlink(tmp)
            except OSError:
                pass


def yaz(p, s):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    _yazma_on_kontrol(p)
    try:
        _atomik_yaz(p, s)
    except OSError as e:
        oldur("DOSYA YAZILAMADI: %s\n"
              "  %s\n"
              "  Bu bir ARAC KUSURU DEGIL, dosya sisteminin hukmudur. Dosyanin ESKI\n"
              "  icerigi DURUYOR (atomik yazim: ya eski ya yeni, yarim dosya birakilmaz)."
              % (p, e))

def satirlar(p):
    return oku(p).split("\n")

def sha(b):
    if isinstance(b, str):
        b = b.encode("utf-8")
    return hashlib.sha256(b).hexdigest().upper()

def sha_dosya(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest().upper()

def norm(s):
    """Karsilastirma normalizasyonu: NFC + sag bosluk kirpma. Icerik DEGISTIRILMEZ."""
    return unicodedata.normalize("NFC", s).rstrip()

def anlamli(s):
    """ANLAMLI SATIR = bos olmayan HER satir (basliklar ve fence-ici DAHIL)."""
    return norm(s) != ""

def anlamli_satirlar(p):
    return [norm(s) for s in satirlar(p) if anlamli(s)]


def _uretilen_haric(L):
    """URETILEN blok (v2 arsiv dizini) H1/H1-KOVA muhasebesinin DISINDADIR.
    Gerekce: o satirlar icerik degil, her `derle`de yeniden hesaplanan turevdir
    (bayt sayilari degisir). Muhasebeye alinirsa her derleme sahte bir 'KAYIP' uretir.
    Icerik kaybi riski YOK: blok tamamen silinse H6 (arsiv dizini) kirmizi yanar."""
    out, ic = [], False
    for s in L:
        d = s.strip()
        if d == V2BAS:
            ic = True; continue
        if d == V2SON:
            ic = False; continue
        if not ic:
            out.append(s)
    return out


def icerik_satirlari(p):
    return [norm(s) for s in _uretilen_haric(satirlar(p)) if anlamli(s)]

def cok_kume(liste):
    d = {}
    for s in liste:
        d[s] = d.get(s, 0) + 1
    return d

def ck_ekle(d, s):
    d[s] = d.get(s, 0) + 1

def ck_sil(d, s):
    if d.get(s, 0) > 0:
        d[s] -= 1
        if d[s] == 0:
            del d[s]
        return True
    return False

def ck_fark(a, b):
    """a'da olup b'de olmayanlar (coklukla)."""
    out = []
    for s, n in a.items():
        k = n - b.get(s, 0)
        if k > 0:
            out.extend([s] * k)
    return out

AYLAR = {"ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6,
         "temmuz": 7, "agustos": 8, "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
         # KISALTMALAR (6 Eyl 2026 — DOGFOOD TURUNUN BULGUSU). hafiza-kur'un KENDI
         # DURUM.md'si aylarca "Son guncelleme: 4 Eyl 2026 · ..." dedi ve H12 ile H14
         # BIRLIKTE kor kaldi: tarih_coz sozlukte "eyl" bulamayip None donunce
         # _h12_tazelik t_son=None uretiyor, H14 de o degeri kullaniyor. Kok `·`
         # ayraci DEGILDI (olculdu: "6 Eylül 2026 · bu dosya ≤8 KB · **x**" COZULUYOR).
         # Anahtarlar slug() ciktisidir; slug("Ağu")=="agu", slug("Şub")=="sub" OLCULDU.
         "oca": 1, "sub": 2, "mar": 3, "nis": 4, "may": 5, "haz": 6,
         "tem": 7, "agu": 8, "eyl": 9, "eki": 10, "kas": 11, "ara": 12}

def tarih_coz(s):
    """ISO (2026-07-28) VEYA Turkce ('25 Temmuz 2026', '25 Temmuz 2026' kalin/yildizli) okur.
    Cozemezse None doner — 'olcemiyorum' demek icin."""
    s = s.strip().strip("*").strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", s)
    if m:
        ay = AYLAR.get(slug(m.group(2)).replace("-", ""))
        if ay:
            try:
                return _dt.date(int(m.group(3)), ay, int(m.group(1)))
            except ValueError:
                return None
    # FABLE Y-10: '25.07.2026' / '25/07/2026' — Turkiye'de EN DOGAL yazim.
    # Cozulemeyince H12 ve H14 birlikte 'OLCEMIYORUM'a dusuyordu: sessiz PASS degil
    # (bu iyi) ama en dogal yazim iki tazelik kapisini birden kore ceviriyordu.
    # GUN-ONCE varsayilir (TR/AB yazimi); ay>12 ise ABD yazimi olarak ikinci deneme yapilir.
    m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", s)
    if m:
        a1, a2, yil = int(m.group(1)), int(m.group(2)), int(m.group(3))
        for gun, ay in ((a1, a2), (a2, a1)):
            try:
                return _dt.date(yil, ay, gun)
            except ValueError:
                continue
        return None
    return None

# SIRA ONEMLIDIR ve tarih_coz ile AYNI olmalidir. BAGIMSIZ DENETIM: DD.MM.YYYY deseni
# eklenince "> Son guncelleme: surum 1.2.2026 · 2026-07-01" satirinda SURUM belirteci
# once eslesiyor, `derle` onu bugunun tarihiyle EZIYOR ve GERCEK damgayi eski birakiyordu
# (yani Y-9'un kapatmaya calistigi kusuru geri getiriyordu). Cozum: her deseni AYRI
# derle, tarih_coz'un sirasiyla dene, ILK COZULEBILENI kullan.
TARIH_DESENLERI = [
    re.compile(r"\*{0,2}\d{4}-\d{2}-\d{2}\*{0,2}"),
    re.compile(r"\*{0,2}\d{1,2}\s+[A-Za-zÇĞİÖŞÜçğıöşü]+\s+\d{4}\*{0,2}"),
    re.compile(r"\*{0,2}\d{1,2}[./]\d{1,2}[./]\d{4}\*{0,2}"),
]

def tarih_belirteci_bul(metin):
    """tarih_coz'un GERCEKTEN cozecegi ilk belirteci dondurur (match nesnesi)."""
    for desen in TARIH_DESENLERI:
        for m in desen.finditer(metin):
            if tarih_coz(m.group(0)) is not None:
                return m
    return None


def tarih_damgasini_guncelle(satir, yeni_tarih):
    """'Son güncelleme' satirindaki TARIHI yerinde degistirir; satirin geri kalanina
    DOKUNMAZ. (Eski surum ilk bosluksuz belirteci degistiriyordu ve
    '> Son güncelleme: **25 Temmuz 2026** · Güncelleyen: X' satirini BOZUYORDU.)"""
    m = re.search(r"Son g[uü]ncelleme:\s*", satir)
    if not m:
        return satir
    bas, kalan = satir[:m.end()], satir[m.end():]
    m2 = tarih_belirteci_bul(kalan)     # H12'nin OKUDUGU belirtecin AYNISI degistirilir
    if not m2:
        return bas + yeni_tarih + ((" " + kalan) if kalan and not kalan[0].isspace() else kalan)
    return bas + kalan[:m2.start()] + yeni_tarih + kalan[m2.end():]


def bugun():
    return _dt.date.today().isoformat()

def simdi_damga():
    return _dt.datetime.now().strftime("%Y-%m-%d-%H%M")

def slug(s):
    s = unicodedata.normalize("NFKD", s)
    tr = {"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
          "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c"}
    s = "".join(tr.get(c, c) for c in s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    # BAGIMSIZ DENETIM: cok uzun bir --baslik dosya adina donunce ham
    # "OSError: [Errno 36] File name too long" veriyordu. Dosya sistemi siniri 255;
    # onek ("0001-") ve uzanti icin pay birakilir.
    if len(s) > 120:
        s = s[:120].rstrip("-")
    return s or "konu"

# B4-5: hata izinin yazilabilecegi TEK yer proje agacidir. Kok cozulur cozulmez
# buraya kaydedilir; cozulemediyse iz DOSYAYA HIC YAZILMAZ (cwd'ye DUSULMEZ).
_IZ_KOK = [""]
_IZ_DIZIN = [""]


def kok_bul(arg):
    if arg:
        k = os.path.abspath(arg)
        if not os.path.isdir(k):
            oldur("--kok yolu YOK: " + k)
        _IZ_KOK[0] = k
        return k
    if os.environ.get("HAFIZA_KOK"):
        k = os.path.abspath(os.environ["HAFIZA_KOK"])
        if not os.path.isdir(k):
            oldur("HAFIZA_KOK yolu YOK: " + k)
        _IZ_KOK[0] = k
        return k
    d = os.path.abspath(os.getcwd())
    while True:
        if os.path.isfile(os.path.join(d, RC_AD)):
            _IZ_KOK[0] = d
            return d
        ust = os.path.dirname(d)
        if ust == d:
            break
        d = ust
    oldur("Kok BELIRSIZ. --kok=<dizin> ver ya da HAFIZA_KOK tanimla ya da "
          + RC_AD + " bulunan bir dizinde kos. Sessizce cwd'ye DUSULMUYOR.")

SON_HATA = [""]          # kapi yalitimi icin: oldur()'un son mesaji

def oldur(msg, kod=2):
    SON_HATA[0] = msg
    sys.stderr.write("HATA: " + msg + "\n")
    sys.exit(kod)

# B6 SIK BETA sabit: AYRAC TEK bu satirda tanimli (kalem5-tarama/IS_EMRI_B6_BETA.md
# KALEM 1) -- faz0/b6_satir_sayisi_mutanti.py bu degeri BURADAN, TEKRAR YAZMADAN
# kullanir (sabotaj SOURCE METNI uzerinde calisir, deger ayrica beyan edilmez).
_ILK_SATIR_ISARET_AYRAC = " "


def _ilk_satir_isaretli(mesaj):
    """B6 SIK β (kalem5-tarama/IS_EMRI_B6_BETA.md, Onur kilidi 4 Eylul 2026):
    `kapi_yalit()`nin (`SystemExit` yakalandiginda) tasidigi TAM `oldur()`
    mesaji eskiden `.split("\n")[0]` ile HUKUM KANALINDA (stdout, `O` listesi)
    TEK SATIRA dusuyordu -- tani ve cozum satirlari SESSIZCE KAYBOLUYORDU
    (OLCULDU: kalem5-tarama/OLCUM_RAPORU_B6.md -- 4 satirlik bir mesajin 3'u,
    %81'i, hic gorunmeden kayboluyordu). Bu fonksiyon kaybi ENGELLEMEZ (hukum
    satiri hala TEK SATIRDIR, uzun mesaj hala kirpilir) -- GIZLENEMEZ kilar:
    kaybin VARLIGINI acikca isaretler.

    SOZLESME:
      - Girdi TEK SATIRLIKSA cikti girdinin AYNISIDIR -- hicbir isaret
        EKLENMEZ.
      - Girdi COK SATIRLIYSA: `ilk_satir + AYRAC + "(+N satir: stderr)"`.
      - `N` = ANLAMLI satir sayisi - 1. "Anlamli" = `splitlines()` SONRASI,
        SONDAKI bos/yalniz-bosluk satirlari ATILMIS liste -- sondaki tek
        `\n` sahte bir "+1" URETMEZ.
      - `.split("\n")` DEGIL `.splitlines()`: Windows'ta `\r` kalintisini
        hukme SIZDIRMAZ ve sondaki newline'i sahte satir SAYMAZ (OLCULDU:
        ikisi de AYRI kusur sinifi).
      - Ilk satirin SAG tarafi KIRPILIR (`rstrip()`) -- `\r` kalintisi
        hukme giremez.
      - ISARET ASCII'dir (diyakritiksiz): motorun mesaj govdesi ASCII-
        Turkcedir, isaret motorun kendi UTF-8 kapisini TETIKLEMEMELI.
      - Girdi BOSSA (`None`, `""`, yalniz bosluk) "bos"tur: isaret
        EKLENMEZ, istisna FIRLATILMAZ -- cagiran GIRDIYI OLDUGU GIBI
        geri alir, kendi dusme zincirini (`or "..."`) BOZULMADAN kosturur.
        "Bos"un tanimi burada ACIKCA yazilidir, ortuk truthy'ye BIRAKILMAZ."""
    if mesaj is None or not mesaj.strip():
        return mesaj
    satirlar = mesaj.splitlines()
    while satirlar and not satirlar[-1].strip():
        satirlar.pop()
    if len(satirlar) <= 1:
        return (satirlar[0] if satirlar else mesaj).rstrip()
    n = len(satirlar) - 1
    return "%s%s(+%d satir: stderr)" % (satirlar[0].rstrip(), _ILK_SATIR_ISARET_AYRAC, n)


def kapi_yalit(O, etiket, fn, *args, **kw):
    """BAGIMSIZ DENETIM: tek bir arsiv dosyasindaki tek bozuk bayt, ILGISIZ 15 kapinin
    da olcumunu iptal ediyordu (oku() -> oldur() -> SystemExit). Aracin kendi ilkesi
    "olcemedigine OLCEMIYORUM der" ve bu KAPI BASINA bir hukumdur. Bu sarmalayici
    olcumu yalitir: basarisiz kapi OLCULEMEDI olur, digerleri RAPORLANIR."""
    SON_HATA[0] = ""
    try:
        return True, fn(*args, **kw)
    except SystemExit:
        ilk = _ilk_satir_isaretli(SON_HATA[0] or "okunamadi")
        O.append("%s: OLCULEMEDI — %s" % (etiket, ilk))
        return False, None

VARSAYILAN_RC = {
    "surum": SURUM,
    "canli": "PROJE_HAFIZA.md",
    "kural_evi_dosya": "CLAUDE.md",
    "tavan_kb": 60,
    "bayatlik_gun": 30,
    "zorunlu_bolumler": [
        "## GUNCEL DURUM", "## SONRAKI ADIM", "## ACIK KARARLAR",
        "## SABIT CERCEVE", "## KIRMIZI CIZGILER", "## KARAR GUNLUGU", "## ARSIV DIZINI"
    ],
    "kural_evi_bolumleri": ["## SABIT CERCEVE", "## KIRMIZI CIZGILER"],
    "kural_isaretleri": ["PAZARLIKSIZ", "MUTLAK KURAL", "KIRMIZI CIZGI", "ASLA"],
    "arsiv_turleri": ["gorev", "test", "kanit", "bulgu", "tasarim", "taslak"],
    "kanonik_artefakt": "",
    "hafiza_gecikme_gun": 2,
    "hafiza_dizini": "arsiv/hafiza",
    "ek_arsiv_dosyalari": [],
}

def rc_oku(kok):
    p = os.path.join(kok, RC_AD)
    if not os.path.isfile(p):
        oldur(RC_AD + " yok — once: python hafiza.py kur --kok=<dizin>")
    d = dict(VARSAYILAN_RC)
    kullanici = _json_coz(RC_AD, oku(p))
    if not isinstance(kullanici, dict):
        oldur("%s bir JSON nesnesi olmali (su an: %s)" % (RC_AD, type(kullanici).__name__))
    d.update(kullanici)
    # Y-3: yapilandirma SINIRDA dogrulanir. Iki ayri zarar vardi:
    #  - sayisal alan metin olursa (tavan_kb: "abc") kapinin ortasinda ham ValueError,
    #  - liste alani metin olursa (kural_isaretleri: "ASLA") for dongusu KARAKTER
    #    geziyordu; kapi cokmuyor ama YANLIS olcuyordu — bu daha kotusu.
    # bayatlik_gun=0 MESRUDUR (en KATI ayar: "her gun guncelle"); hafiza_gecikme_gun=0
    # de bilincli kapatmadir. Ikisine de 1 dayatmak, DUN gecerli bir .hafizarc'i BUGUN
    # kullanilamaz yapardi — bagimsiz denetimde regresyon olarak olculdu.
    for alan, en_az in (("tavan_kb", 1), ("bayatlik_gun", 0), ("hafiza_gecikme_gun", 0)):
        d[alan] = tamsayi(d.get(alan), "%s > %s" % (RC_AD, alan), en_az=en_az)
    for alan in ("zorunlu_bolumler", "kural_evi_bolumleri", "kural_isaretleri",
                 "arsiv_turleri", "ek_arsiv_dosyalari"):
        if not isinstance(d.get(alan), list):
            oldur("%s > %s bir LISTE olmali (su an: %s). Ornek: \"%s\": [\"...\"]\n"
                  "  Metin yazilirsa kapi CAKMAZ ama harf harf gezer — sessizce yanlis olcer."
                  % (RC_AD, alan, type(d.get(alan)).__name__, alan))
        for e in d[alan]:
            if not isinstance(e, str):
                oldur("%s > %s icinde metin-olmayan oge var: %r" % (RC_AD, alan, e))
    for alan in ("canli", "kural_evi_dosya", "hafiza_dizini", "kanonik_artefakt"):
        if not isinstance(d.get(alan), str):
            oldur("%s > %s bir METIN olmali (su an: %s)"
                  % (RC_AD, alan, type(d.get(alan)).__name__))
    if not d["canli"].strip():
        oldur("%s > canli BOS olamaz (canli hafiza dosyasinin adi)" % RC_AD)
    # YOL alanlarinin ICERIGI de sinirda dogrulanir: mutlak yol / '..' / NUL bayti,
    # os.listdir icinde ham FileNotFoundError / ValueError uretiyordu (olculdu).
    for alan in ("canli", "kural_evi_dosya", "hafiza_dizini"):
        v = d[alan]
        if "\x00" in v:
            oldur("%s > %s NUL bayti iceriyor — gecersiz yol." % (RC_AD, alan))
        if os.path.isabs(v) or (len(v) > 1 and v[1] == ":"):
            oldur("%s > %s MUTLAK yol olamaz (proje kokune GORE olmali): %r"
                  % (RC_AD, alan, v))
        if ".." in v.replace("\\", "/").split("/"):
            oldur("%s > %s '..' iceremez (proje kokunun disina cikamaz): %r"
                  % (RC_AD, alan, v))
    if not d["hafiza_dizini"].strip().strip("/\\"):
        oldur("%s > hafiza_dizini BOS olamaz (ornek: \"arsiv/hafiza\")" % RC_AD)
    # politika gerekceleri: H15 "bilincliyse gerekce yaz" diyor — o gerekcenin
    # OKUNDUGU yer burasi (yoksa mesaj YERINE GETIRILEMEYEN bir talimat olurdu).
    if not isinstance(d.get("politika_gerekce", {}), dict):
        oldur("%s > politika_gerekce bir NESNE olmali (ornek: "
              "{\"tavan_kb\": \"devralinan dosya 2 MB\"})" % RC_AD)
    d.setdefault("politika_gerekce", {})
    _asistan_rc_dogrula(d)                      # P3: `asistan` listesi (yoksa [])
    return d

# ------------------------------------------------------- beyan defterleri (Y-3)
#
# FABLE Y-3 — HAM TRACEBACK SINIFI.
# Defterler (_KOVA / _DUZELTMELER / _KORUNAN / _CIPA / _TASINMA / _ZINCIR) ELLE
# duzenlenebilen dosyalardir; birinin bozulmasi cok muhtemeldir. Bozulunca program
# ham Python traceback'i veriyordu. Bunun iki zarari var:
#   (1) Hukum yanlis okunuyor: traceback "ARAC bozuk" der, oysa dogru hukum
#       "DEFTER bozuk, elle duzelt"tir.
#   (2) Bir denetimde ham traceback "bu arac olgun degil" delili sayilir.
# Bu yuzden BUTUN defter okumalari tek kapidan gecer ve BICIM de dogrulanir.
# Defterler denetim izidir: burada asla otomatik onarim yapilmaz, yalniz temiz hata.

def defter_hata(ad, mesaj):
    oldur("DEFTER BOZUK — %s\n  %s\n"
          "  Defterler DENETIM IZIDIR; bu arac onlari otomatik ONARMAZ.\n"
          "  Yol: elle duzelt ya da surum kontrolunden geri al, sonra:\n"
          "       python hafiza.py muhur \"defter elle duzeltildi: <neden>\"" % (ad, mesaj))

def _json_coz(ad, metin):
    """IKINCI TUR DERSI: json.loads YALNIZ JSONDecodeError atmaz.
    Asiri ic-ice girdi -> RecursionError; 4300+ haneli sayi -> ValueError (Py3.11+).
    Ikisi de bagimsiz denetimde ham traceback uretti. Hepsi burada kapanir."""
    try:
        return json.loads(metin)
    except json.JSONDecodeError as e:
        defter_hata(ad, "gecersiz JSON — satir %d, sutun %d: %s" % (e.lineno, e.colno, e.msg))
    except RecursionError:
        defter_hata(ad, "JSON COK DERIN IC ICE — ayristirilamadi (makul olmayan derinlik).")
    except ValueError as e:
        defter_hata(ad, "JSON degeri islenemedi: %s" % e)

def defter_yukle(p, bos):
    """JSON defterini temiz hatayla yukler. Yoksa `bos`in KOPYASINI dondurur."""
    ad = os.path.basename(p)
    if not os.path.isfile(p):
        return json.loads(json.dumps(bos))
    v = _json_coz(ad, oku(p))           # oku(): UTF-8 / dizin / FIFO hatasini temizler
    if not isinstance(v, type(bos)) or isinstance(v, bool) != isinstance(bos, bool):
        defter_hata(ad, "en ust duzey %s olmali, %s bulundu."
                    % (type(bos).__name__, type(v).__name__))
    return v

def _tip_adi(t):
    return "/".join(x.__name__ for x in (t if isinstance(t, tuple) else (t,)))

def defter_liste(p, anahtar, alan_tipleri):
    """{anahtar: [ {...} ]} defterini yukler; her kaydin alanlarini VE TIPLERINI dogrular.

    IKINCI TUR DERSI: alanin VAR olmasi yetmiyordu. `_KORUNAN.json > dosya: 5` gibi
    yanlis TIPLI bir alan, os.path.join / re.escape / unicodedata.normalize icinde
    ham TypeError traceback'i uretiyordu. Sema sinirda dogrulanir."""
    ad = os.path.basename(p)
    d = defter_yukle(p, {anahtar: []})
    kayitlar = d.get(anahtar, [])
    if not isinstance(kayitlar, list):
        defter_hata(ad, "'%s' bir liste olmali, %s bulundu." % (anahtar, type(kayitlar).__name__))
    for i, k in enumerate(kayitlar, 1):
        if not isinstance(k, dict):
            defter_hata(ad, "'%s' icindeki %d. kayit nesne degil (%s)."
                        % (anahtar, i, type(k).__name__))
        for alan, tip in alan_tipleri.items():
            if alan not in k:
                defter_hata(ad, "'%s' icindeki %d. kayitta zorunlu alan yok: %s"
                            % (anahtar, i, alan))
            if not isinstance(k[alan], tip) or isinstance(k[alan], bool):
                defter_hata(ad, "'%s' icindeki %d. kayitta '%s' alani %s olmali, %s bulundu."
                            % (anahtar, i, alan, _tip_adi(tip), type(k[alan]).__name__))
    d[anahtar] = kayitlar
    return d

def metin_listesi(deger, ad, alan):
    """Bir listenin TUM ogeleri metin mi? (norm()/join() TypeError'lerinin kaynagi)"""
    if not isinstance(deger, list):
        defter_hata(ad, "'%s' bir liste olmali, %s bulundu." % (alan, type(deger).__name__))
    for i, e in enumerate(deger, 1):
        if not isinstance(e, str):
            defter_hata(ad, "'%s' icindeki %d. oge metin degil (%s): %r"
                        % (alan, i, type(e).__name__, e))
    return deger

def jsonl_yukle(p, zorunlu_alanlar, atla_bos=True):
    """Satir-basina-JSON defterini temiz hatayla yukler."""
    ad = os.path.basename(p)
    if not os.path.isfile(p):
        return []
    cikti = []
    for n, s in enumerate(oku(p).split("\n"), 1):
        if not s.strip():
            if atla_bos:
                continue
        k = _json_coz("%s (%d. satir)" % (ad, n), s)
        if not isinstance(k, dict):
            defter_hata(ad, "%d. satir bir nesne degil (%s)." % (n, type(k).__name__))
        eksik = [alan for alan in zorunlu_alanlar if alan not in k]
        if eksik:
            defter_hata(ad, "%d. satirda zorunlu alan yok: %s" % (n, ", ".join(eksik)))
        cikti.append(k)
    return cikti

def kok_disina_mi(kok, p0):
    """Yol PROJE AGACININ DISINA mi cikiyor? (realpath tabanli, ara bilesenler dahil)

    BAGIMSIZ DENETIM 4. TUR — uc ayri kacis olculdu:
      K-1 HARDLINK: islink() False, realpath proje icini gosterir; tek ayirt edici
          olcut st_nlink > 1'dir (ayni inode disarida da adlandirilmis).
      K-2 ARA DIZIN: link 'arsiv'te, 'arsiv/hafiza'da degil -> islink(yaprak) False.
          Bu yuzden 'islink(d) and _kacis(d)' YANLISTI; kosul yalniz kacis olmali.
      K-3 realpath zaten ara bilesenleri cozer; onemli olan LISTEYE almaktir.

    FABLE 3. TUR · B-2/B-3: bu islev yol_on_kontrol'un ICINDE kapali bir yardimciydi,
    yani YALNIZ .hafizarc'tan tureyen yollara uygulanabiliyordu. CLI'dan gelen
    --hedef / --dosya / --canli hicbir zaman buradan gecmiyordu ve `emekli --hedef`
    proje agacinin DISINA kalici yaziyordu (kapi YESIL, exit 0). Modul duzeyine
    cikarildi ki TEK bir kacis tanimi olsun ve her yol ayni kapidan gecsin."""
    try:
        g = os.path.realpath(p0)
        k = os.path.realpath(kok)
    except OSError:
        return True
    return not (g == k or g.startswith(k + os.sep))

def cli_yol_coz(kok, deger, arg_adi, taban=None):
    """CLI'dan gelen HER yol argumaninin gectigi TEK KAPI.

    FABLE 3. TUR DERSI: 4. turda kacis sinifini symlink/hardlink icin kapatip
    CLI argumani icin acik birakmisim; denetci "baktigin vektoru kapattin, SINIFI
    degil" dedi ve haklıydı. Bu yuzden duzeltme tek tek yuzeylere degil, bir
    GECIDE yapildi: yeni bir yol argumani eklendiginde de buradan gecmek zorunda.

    Reddedilenler: NUL bayti · proje agacinin disina cikan her yol (mutlak yol,
    `../` ile tirmanma, symlink ile disari baglanan yol). Kabul: kok-goreli
    (ya da `taban`-goreli) ve realpath'i kok agacinda kalan yollar."""
    if deger is None:
        return None
    if "\x00" in deger:
        oldur("%s NUL bayti iceriyor — gecersiz yol." % arg_adi)
    # D-1: POSIX'te '\\' dosya adinda MESRU bir karakterdir; yalniz Windows'ta ayractir.
    ham = deger.replace("\\", "/") if os.sep == "\\" else deger
    parcalar = [x for x in ham.split("/") if x not in ("", ".")]
    if os.path.isabs(deger) or (len(deger) > 1 and deger[1] == ":"):
        tam = deger                       # mutlak: oldugu gibi coz, asagida reddedilir
    else:
        tam = os.path.join(taban or kok, *parcalar) if parcalar else (taban or kok)
    if kok_disina_mi(kok, tam):
        oldur("%s PROJE AGACININ DISINA cikiyor: %s\n"
              "  Cozumlenen yol: %s\n"
              "  Kok           : %s\n"
              "  Hafiza ve denetim izi proje agacinin DISINDA yasayamaz; disari yazmak\n"
              "  ya da disaridan okumak bu araca YASAKTIR (mutlak yol ve '..' dahil)."
              % (arg_adi, deger, os.path.realpath(tam), os.path.realpath(kok)))
    return tam

def kok_goreli(kok, tam):
    """Deftere YAZILACAK kanonik bicim: proje kokune GORELI, '/' ayracli.

    IC DENETIM (O-5): `korunan` kullanicinin verdigi HAM metni (`/mutlak/yol/X.md`,
    `./X.md`, `a/../X.md`) deftere yaziyordu. Sonuclari: (a) proje tasininca H8
    "KORUNAN dosya yok" diyor ve proje tasinamaz/klonlanamaz hale geliyor,
    (b) _KORUNAN.json surum kontrolune YEREL MUTLAK YOL siziyor, (c) tekillestirme
    ham metne baktigi icin AYNI dosya icin dort ayri korunan blok acilabiliyor."""
    try:
        rel = os.path.relpath(os.path.realpath(tam), os.path.realpath(kok))
    except (OSError, ValueError):
        rel = tam
    # D-1: ayrac cevirisi yalniz Windows'ta; POSIX'te '\\' dosya adinin PARCASIDIR.
    return rel.replace("\\", "/") if os.sep == "\\" else rel


def _rel(p, kok):
    """Ekrana BASILACAK kanonik bicim: koke goreli, '/' ayracli — TEK YER.

    D-1 karari burada YASAR: POSIX'te '\\' bir dosya adinin MESRU parcasidir,
    ayrac DEGILDIR; ceviri yalniz os.sep == '\\' iken yapilir. Bu fonksiyondan
    ONCE karar 22 cagri yerinde ELLE tekrarlaniyordu: 18'i kosulsuz (D-1'i ihlal),
    4'u hic yok (cikti platforma bagli). Olculdu 14 Agu 2026, gercek Windows
    kosumunda `devral`in "YEDEK:" satiri ters bolu bastı.

    `kok_goreli` ile KARISTIRMA: o DEFTERE yazilan bicimi uretir ve realpath
    cozer (symlink'i duzler). Bu, EKRANA basilan bicimi uretir ve realpath
    COZMEZ — kullaniciya verdigi yolu gostermek icin.
    """
    try:
        r = os.path.relpath(p, kok)
    except (OSError, ValueError):
        return str(p)
    return r.replace("\\", "/") if os.sep == "\\" else r
def yol_on_kontrol(y, dizinler=(), dosyalar=(), sessiz=False):
    """Beklenen DIZIN gercekten dizin mi, beklenen DOSYA gercekten duzenli dosya mi?

    BAGIMSIZ DENETIM 2. TUR: bu kontrol yokken `arsiv/hafiza` silinmis/dosya yapilmis,
    `gunluk` dosya, `_ZINCIR.jsonl` DIZIN gibi hallerde arac os.listdir/os.makedirs/
    open icinde patliyor ve "BEKLENMEYEN DURUM — ARAC KUSURU" diyordu. Oysa hukum
    "PROJE YAPISI bozuk"tur. Ayrica _ZINCIR.jsonl bir FIFO ise append SONSUZA KADAR
    ASILIYORDU — burada yakalanir."""
    cok_adli = []

    def _kacis(p0):
        """TEK TANIM: modul duzeyindeki kok_disina_mi'ye baglidir (B-2/B-3)."""
        return kok_disina_mi(y.kok, p0)

    _ic_ad_onbellek = {}

    def _proje_ici_ad_sayisi(dev, ino):
        """Proje agacinda ayni inode'u tasiyan ad sayisi (bir kez taranir)."""
        if not _ic_ad_onbellek:
            _ic_ad_onbellek["_"] = {}
            # BAGIMSIZ DENETIM 6. TUR: hariç tutulan dizinlerdeki (.git/node_modules)
            # proje ICI bir ad, "proje DISINDA ad var" diye YANLIS etiketleniyordu.
            # Sayim, proje agacinin TAMAMINI gezmelidir — burada aradigimiz sey
            # "kac ad proje icinde", dizinin turu onemli degil.
            for r0, d0, f0 in os.walk(y.kok):
                for f in f0:
                    try:
                        st0 = os.lstat(os.path.join(r0, f))
                    except OSError:
                        continue
                    if stat.S_ISREG(st0.st_mode) and st0.st_nlink > 1:
                        k0 = (st0.st_dev, st0.st_ino)
                        _ic_ad_onbellek["_"][k0] = _ic_ad_onbellek["_"].get(k0, 0) + 1
        return _ic_ad_onbellek["_"].get((dev, ino), 0)

    def _cok_adli(p0):
        """Ayni icerik PROJE DISINDA da adlandirilmis mi?

        BAGIMSIZ DENETIM 5. TUR (ENGELLEYICI): ilk halim yalnizca st_nlink > 1'e
        bakiyordu — yani "baska ad var mi" diye soruyordu, oysa sorulmasi gereken
        "proje DISINDA ad var mi". Sonuc: `cp -al` / `rsync --link-dest` ile alinmis
        siradan bir yedek, ORIJINAL projede HER komutu exit 2 ile durduruyordu.
        Dogru olcum: proje agacindaki ayni inode adlarini say; sayi st_nlink'e esitse
        disarida ad YOKTUR."""
        try:
            st = os.stat(p0)
        except OSError:
            return False
        if not stat.S_ISREG(st.st_mode) or st.st_nlink <= 1:
            return False
        return _proje_ici_ad_sayisi(st.st_dev, st.st_ino) < st.st_nlink
    for d in dizinler:
        if os.path.lexists(d):
            if not os.path.isdir(d):
                oldur("DIZIN OLMASI GEREKEN YOL DIZIN DEGIL: %s\n"
                      "  Bir dosya, kirik link ya da link dongusu kaplamis olabilir.\n"
                      "  Tasi ya da sil, sonra komutu yinele." % d)
            if _kacis(d):
                oldur("DIZIN PROJE DISINA BAGLI: %s -> %s\n"
                      "  Hafiza ve denetim izi proje agacinin DISINDA yasayamaz "
                      "(surum kontrolu kapsamaz, sessizce yok olabilir)." % (d, os.path.realpath(d)))
    for f in dosyalar:
        # os.path.exists() KIRIK LINK ve LINK DONGUSU icin False doner — bagimsiz
        # denetimde bu delik uzerinden `derle`/`muhur` zinciri PROJE DISINA yazdi ve
        # kapi YESIL kaldi. lexists() ikisini de gorur.
        if not os.path.lexists(f):
            continue
        if _kacis(f):
            oldur("DEFTER/DOSYA PROJE DISINA BAGLI: %s -> %s\n"
                  "  Denetim izi proje agacinin DISINDA tutulamaz." % (f, os.path.realpath(f)))
        if _cok_adli(f):
            # BAGIMSIZ DENETIM 5. TUR: bunu OLDURUCU yapmak asiriydi — `cp -al` /
            # `rsync --link-dest` ile alinmis SIRADAN bir yedek, orijinal projede her
            # komutu durduruyordu. Disarida bir ad olmasi bir GERCEKTIR (yazma oraya da
            # islenir), ama hafiza disiplininin ihlali DEGILDIR. Dogru davranis:
            # RAPORLA, DURDURMA. Kapi bunu bulgu yapar; yazan komut uyarir ve devam eder.
            cok_adli.append(f)
        if not duzenli_dosya(f):
            oldur("DUZENLI DOSYA OLMASI GEREKEN YOL BOYLE DEGIL: %s\n"
                  "  Dizin, FIFO, soket, kirik link ya da link dongusu olabilir. "
                  "Bu yol YAZILAMAZ." % f)
    if cok_adli and not sessiz:
        sys.stderr.write(
            "UYARI: %d dosyanin proje DISINDA da bir adi var (hardlink). Arac ATOMIK\n"
            "  yazar (gecici dosya + os.replace), yani BAG KOPAR: proje DISINDAKI ad\n"
            "  ESKI icerikte KALIR ('cp -al' ile alinmis yedek artik GUNCELLENMEZ).\n"
            "  Islem SURUYOR; olcum icin: python hafiza.py kapi\n  - %s\n"
            % (len(cok_adli), "\n  - ".join(_rel(x, y.kok)
                                             for x in cok_adli[:4])))
    return cok_adli

def _korunacak_dosyalar(y, rc=None):
    """yol_on_kontrol'e verilecek TAM dosya listesi. K-3: eskiden yalniz 9 sabit defter
    ve canli vardi; HAFIZA_*.md arsiv hedefleri, politika dosyalari ve ek_arsiv_dosyalari
    kapsam disindaydi ve `emekli --hedef` disariya yaziyordu."""
    d = [y.zincir, y.kova, y.duzelt, y.tasinma, y.korunan, y.cipa, y.snap,
         y.yeni, y.canli, y.kural, y.plan, y.konular]
    if os.path.isdir(y.h):
        try:
            d += [os.path.join(y.h, f) for f in sorted(os.listdir(y.h))
                  if re.match(r"^HAFIZA_.*\.md$|^_BLOKLASTIRMA_ONCESI_.*\.md$", f)]
        except OSError:
            pass
    # bugun yazilacak bloklastirma yedegi henuz YOKKEN de kapsanmali
    d.append(os.path.join(y.h, "_BLOKLASTIRMA_ONCESI_%s.md" % bugun()))
    for rel in (rc or {}).get("ek_arsiv_dosyalari", []):
        if isinstance(rel, str):
            d.append(_yol(y.kok, rel))
    return tuple(d)

KILIT = [None, None]        # [yol, inode] — inode: B-7 (yaris penceresi)

def kilit_al(y):
    """Yazan komutlar icin TEK YAZAR kilidi.

    BAGIMSIZ DENETIM 7. TUR (ORTA-YUKSEK): hicbir yazma komutunda kilit yoktu; iki
    oturum ayni anda `derle` kosunca ikisi de canliyi okuyup ayri ayri yaziyor,
    ikinci yazim birincinin blogunu EZIYORDU -> H1 'KAYIP' + kalici kirmizi
    (13 denemenin 2'sinde uretildi). `derle` oturum kapanisinin standart komutu
    oldugu icin bu olagan bir senaryo."""
    os.makedirs(y.h, exist_ok=True)
    p = os.path.join(y.h, ".kilit")
    rel = _rel(p, y.kok)
    # KALEM 2 (besli-paket/IS_EMRI_B4.md, B4-4, "Ek (kok)"): `.kilit` acilisi
    # hicbir on-kontrolden GECMIYORDU; os.open'in ham PermissionError'i hicbir
    # dala girmeden SON AGA dusuyor, "ARAC KUSURUDUR" yanlis teshisi basiliyordu
    # (olculdu: `arsiv/hafiza` salt-okunurken `muhur`, `not`/`karar`/`kur`'un
    # aksine TEMIZ teshis vermiyordu — B4-4'un GERCEK kapsami 4/4 degil 1/4'tu).
    # `_yazma_on_kontrol` AYNI izin sinifini once yakalar; os.open'a hic ulasilmaz.
    # Son ag yine de son savunma olarak KALIR (asagidaki `_guvenli_calistir`daki
    # EACCES/EPERM/EROFS dali) — bu on-kontrol yaris penceresini KAPATMAZ.
    _yazma_on_kontrol(p, kod=3)
    # FABLE 3. TUR · B-9: `.kilit` bir DIZIN ise once alakasiz "DUZENLI DOSYA
    # BEKLENIYORDU" sonra "BASKA YAZMA ISLEMI SURUYOR" basiliyordu; os.remove bir
    # dizini silemedigi icin kilit KALICI oluyor ve tani YANLIS yonlendiriyordu.
    # Tek, dogru hukum:
    if os.path.isdir(p) and not os.path.islink(p):
        oldur("KILIT YOLU BIR DIZIN: %s\n"
              "  Bu bir kilit degil; arac onu ne alabilir ne birakabilir "
              "(kalici kilit).\n"
              "  Elle kaldir (icini bosaltip dizini sil), sonra: python hafiza.py kapi"
              % rel)
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        sahip = ""
        try:
            sahip = oku(p).strip()[:120]
        except SystemExit:
            pass
        # FABLE 3. TUR · B-5 kardesi: "islem yoksa sil" tavsiyesi kullaniciyi
        # bayat kilit silmeye itiyordu ama BAYAT MI degil mi olculmuyordu.
        # Olcup soyluyoruz; SILMIYORUZ (pid yeniden kullanimi yanlis devralma uretir).
        oldur("BASKA BIR YAZMA ISLEMI SURUYOR (kilit: %s)\n"
              "  %s\n"
              "  Tani: %s\n"
              "  Ayni anda iki yazma, canli hafizada KAYIP GUNCELLEME uretir.\n"
              "  Oteki islem bittiginde yeniden dene."
              % (rel, sahip, _kilit_tanisi(sahip, rel)))
    # B4-1 (Fable 4. tur, YUKSEK) — SAHIPLIK, O_EXCL BASARILI OLUR OLMAZ KAYDEDILIR.
    # Eskiden bu iki atama asagidaki `with` blogundan SONRAYDI. ENOSPC gibi bir hal
    # yazmayi (ya da kapanistaki flush'i) dusurdugunde sahiplik HIC kaydedilmiyordu;
    # atexit'teki `kilit_birak` ilk satirinda `if not p: return` ile cikiyor, dosya
    # KALIYOR ve proje KALICI olarak yazmaya kapaniyordu — arac ici cikis yolu yok.
    # Olculdu: faz0/ortam_olcum.sh B4-1 kolu ("disk bosaldiktan sonra kalan .kilit: 1").
    # Sira artik dogru: once SAHIPLENIR, sonra yazilir. Yazma duserse kilit BIZIMDIR
    # ve birakilir.
    KILIT[0] = p
    # IC DENETIM (B-7): "pid yoksa bizimdir" kurali, BASKA bir surecin O_EXCL ile
    # actigi ama pid'ini HENUZ yazmadigi kilidi de silebiliyordu (mikrosaniyelik
    # pencere; aracin kendi tavsiyesi 'kilidi elle sil' oldugu icin senaryo gercekci).
    # Artik olusturdugumuz dosyanin KIMLIGINI (inode) sakliyoruz; birakirken ayni
    # dosya degilse dokunmuyoruz. `stat(p)` DEGIL `fstat(fd)`: yol yeniden cozulurse
    # araya baska bir dosya girebilir; fd elimizdeki dosyanin ta kendisidir.
    try:
        KILIT[1] = os.fstat(fd).st_ino
    except OSError:
        KILIT[1] = None
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("pid=%d · %s · komut: %s\n"
                % (os.getpid(), _dt.datetime.now().isoformat(timespec="seconds"),
                   " ".join(sys.argv[1:])[:100]))
    return p

def agactaki_kilitler(kok):
    """Proje agacindaki TUM `.kilit` dosyalarini bulur (goreli yollar).

    A-1'IN KENARI (v2.4.1): `devral` kilidini YENI ad alaninda alir
    (`arsiv/hafiza/v2/.kilit`); dolayisiyla ESKI ad alanindaki bir yazari
    (`arsiv/hafiza/.kilit`) GOREMEZ — oysa ikisi de AYNI canli hafiza dosyasina
    yazar. `kilit_al`i tek bir yola baglamak SINIFI degil O YOLU kapatir.
    Sinir: agactaki her kilit. (`devral` zaten tum agaci `onceki_kurulum_izleri`
    icin tariyor; bu tarama ek maliyet getirmez.)"""
    bulunan = []
    haric = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
    try:
        for r0, d0, f0 in os.walk(kok):
            d0[:] = [d for d in d0 if d not in haric]
            for f in f0:
                if f == ".kilit":
                    bulunan.append(_rel(os.path.join(r0, f), kok))
    except OSError:
        pass                      # tarayamiyorsak "yok" DEMEYIZ; cagiran yeri okur
    return sorted(bulunan)


def _kilit_pid(metin):
    """Kilit dosyasindaki pid (yoksa None)."""
    m = re.search(r"pid=(\d+)", metin or "")
    return int(m.group(1)) if m else None

def _surec_yasiyor_win(pid):
    """Windows'ta pid canliligi. os.kill(pid, 0) BURADA VARLIK SINAMAZ.

    Y-1 (Faz A, dokunus 1) — OLCULDU (CI run #2, faz0/win_kill_probu.py, win32
    py3.11): os.kill(pid, 0) hem YASAYAN hem OLU pid icin ISTISNA ATMADI.
    Sebep: Windows'ta `signal.CTRL_C_EVENT == 0`'dir; cagri bir varlik sinamasi
    degil Ctrl+C YAYINI denemesidir (bpo-14480 CLOSED-REJECTED). Cagri zararsiz
    (olculdu: cocuk surec hayatta kaldi) ama HICBIR SEY OLCMEZ — asagidaki POSIX
    dalinin `except (OSError, AttributeError)` kolu Windows'ta HIC calismaz ve
    teshis HER ZAMAN "pid YASIYOR" der. Sonucu: bayat kilit asla taninamaz,
    B4-1'in sizan kilidi Windows'ta temizlenemez, ve arac kullaniciya kendinden
    emin bicimde YANLIS seyi soyler.

    ctypes STDLIB'dir; CLAUDE.md 4'teki sifir-bagimlilik cizgisi korunur.
    Donusler — 'bilmiyorum' ile 'yok' BILEREK ayrilir (doktrin 2):
      handle + STILL_ACTIVE           -> True   surec VAR ve calisiyor
      handle + baska cikis kodu       -> False  surec BITMIS (handle acik kalmis)
      ERROR_ACCESS_DENIED (5)         -> True   surec VAR, erisemiyoruz
      ERROR_INVALID_PARAMETER (87)    -> False  boyle bir pid YOK
      baska hata / ctypes yok         -> None   OLCULEMEDI

    BILINEN SINIR (olculmedi): STILL_ACTIVE 259'dur ve 259 ayni zamanda gecerli
    bir cikis kodudur. Tam 259 ile cikmis bir surec 'yasiyor' gorunur. Nadir;
    daha genis cozum (job object / surec baslangic zamani) bu turun disinda."""
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p     # 64-bit handle c_int'e SIGMAZ
        k32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        k32.CloseHandle.argtypes = (ctypes.c_void_p,)
        h = k32.OpenProcess(0x1000, False, pid)       # QUERY_LIMITED_INFORMATION
        if not h:
            _hata = ctypes.get_last_error()
            if _hata == 5:                            # ERROR_ACCESS_DENIED
                return True
            if _hata == 87:                           # ERROR_INVALID_PARAMETER
                return False
            return None
        try:
            k32.GetExitCodeProcess.argtypes = (ctypes.c_void_p,
                                               ctypes.POINTER(ctypes.c_ulong))
            _kod = ctypes.c_ulong(0)
            if k32.GetExitCodeProcess(h, ctypes.byref(_kod)):
                return _kod.value == 259              # STILL_ACTIVE
            return None
        finally:
            k32.CloseHandle(h)
    except Exception:                                 # noqa: BLE001
        return None                                   # OLCULEMEDI — 'yok' DEMEYIZ


def _surec_yasiyor(pid):
    """pid hala calisiyor mu? Olcemiyorsak None doneriz — 'yok' DEMEYIZ."""
    if pid is None:
        return None
    if sys.platform == "win32":
        return _surec_yasiyor_win(pid)
    try:
        os.kill(pid, 0)                       # POSIX: sinyal yollamadan varlik sinamasi
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                           # baskasinin sureci: VAR
    except (OSError, AttributeError):
        return None                           # kisitli ortam: OLCEMIYORUZ

def _kilit_yasi(metin):
    """Kilit dosyasindaki zaman damgasindan yas (saniye); cozulemezse None."""
    m = re.search(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", metin or "")
    if not m:
        return None
    try:
        return (_dt.datetime.now() - _dt.datetime.fromisoformat(m.group(1))).total_seconds()
    except ValueError:
        return None

def _kilit_tanisi(sahip, rel):
    pid = _kilit_pid(sahip)
    yasiyor = _surec_yasiyor(pid)
    if pid is None:
        return ("kilit dosyasinda pid YOK — yarim yazilmis (ornegin disk dolarken) ya da "
                "elle olusturulmus. Sahibi belirlenemedigi icin BU KILIT BAYAT SAYILIR: "
                "%s dosyasini sil, sonra `python hafiza.py kapi` ile durumu OLC." % rel)
    if yasiyor is True:
        # O-3: elimizdeki zaman damgasini KULLAN. pid yeniden kullanimi siradan bir
        # olaydir (kutu yeniden basladi, konteyner yeniden kuruldu); "YASIYOR, BEKLE"
        # demek kullaniciyi SONSUZA KADAR bekletebilirdi.
        yas = _kilit_yasi(sahip)
        if yas is not None and yas > 3600:
            return ("pid %d su an yasiyor gorunuyor AMA kilit %.1f saat once yazilmis — "
                    "bu araci hicbir komutu o kadar surmez. Buyuk olasilikla pid YENIDEN "
                    "KULLANILMIS (kutu/konteyner yeniden basladi). Islemin surdugunden "
                    "emin degilsen %s dosyasini sil." % (pid, yas / 3600.0, rel))
        return "pid %d YASIYOR — gercekten suren bir islem var, BEKLE" % pid
    if yasiyor is False:
        return ("pid %d ARTIK YOK — bu kilit BAYAT (cokme kalintisi). Silmen guvenli: "
                "%s dosyasini sil, sonra `python hafiza.py kapi` ile durumu OLC. "
                "Arac OTOMATIK silmez: pid yeniden kullanimi yanlis devralma uretebilir "
                "ve kilit tam da kayip guncellemeyi onlemek icin var." % (pid, rel))
    return ("pid %d icin canlilik OLCULEMEDI (bu platformda sinanamiyor) — "
            "islemin bittiginden EMINSEN kilidi elle sil" % pid)

def kilit_birak():
    """FABLE 3. TUR · B-5: eskiden kosulsuz os.remove yapiyordu. Kilit bayat sanilip
    elle silinir ve yerine YENI bir yazicinin kilidi konursa, bu surecin atexit'i
    O YENI YAZICININ kilidini siliyordu — yani kilidin var olus nedeni (tek yazar)
    tam da yaris aninda cokuyordu. Artik SAHIPLIK dogrulanir: dosyadaki pid benim
    pid'im degilse DOKUNULMAZ."""
    p, ino = KILIT[0], KILIT[1]
    KILIT[0] = KILIT[1] = None
    if not p:
        return
    try:
        if not os.path.isfile(p):
            return
        if ino is not None and os.stat(p).st_ino != ino:
            return                            # B-7: bu ARTIK bizim actigimiz dosya degil
        with open(p, encoding="utf-8", errors="replace") as f:
            icerik = f.read()
        # BAGIMSIZ DENETIM (v2.4 ic tur) · Y-4: kosul "pid benim degilse dokunma"
        # idi; ama ENOSPC gibi bir hal `kilit_al`in O_EXCL ile ACTIGI dosyaya pid
        # YAZAMADAN dusururse icerik BOS kalir ve pid None olur -> KENDI biraktigimiz
        # kilidi bir daha SILEMEZ, proje KALICI olarak yazmaya kapanirdi (olculdu).
        # Dogru kural: KILIT[0] doluysa bu dosyayi BIZ olusturduk (O_EXCL). Yalniz
        # icinde BASKA bir pid varsa dokunmayiz; pid yoksa bizimdir, sileriz.
        _p = _kilit_pid(icerik)
        if _p is not None and _p != os.getpid():
            return                            # BASKASININ kilidi — dokunma
        os.remove(p)
    except OSError:
        pass

def zincir_butunlugu_sart(y):
    """Yazmadan ONCE: zincir VAR ve BOS DEGIL mi?

    KENDI BULDUGUMUZ, B-1'IN KARDESI (denetci yalniz 0-bayta indirmeyi olcmustu):
    zinciri SILMEK de ayni aklamayi yapiyordu. Silinmis zincirde `muhur` yeni bir
    GENESIS halkasi yaziyor, o halkanin yuku TAHRIF EDILMIS dosyalarin SHA'larini
    kapsiyor ve tahrif mesru bir zincirle KALICI olarak temize cikiyordu.

    IC DENETIM (Y-5): ILK duzeltmem capayi `_CIPA.json`'a baglamisti — yani saldirgan
    TEK BIR `rm _CIPA.json` ile sarti atlatip `kur` kosarak her tahrifi akliyordu,
    ustelik zincirde KESINTI BILE BIRAKMADAN. Ayni sinifin ucuncu kiligi. Dogru capa
    `.hafizarc`: proje "kurulu" oldugunu ORADA beyan eder ve orasi zincir yukunun
    (politika:.hafizarc) parcasidir — silinmesi de kacamak degil, AYRI bir bulgudur.
    Artik UC dosyanin tutarliligi birlikte aranir: .hafizarc varsa _CIPA.json da
    _ZINCIR.jsonl de VAR ve DOLU olmalidir."""
    if not os.path.isfile(os.path.join(y.kok, RC_AD)):
        return                                  # henuz kurulmamis: ilk halka yazilacak
    if not os.path.isfile(y.cipa):
        oldur("_CIPA.json YOK ama proje KURULU (%s duruyor).\n"
              "  Cipa H1'in KANIT TABANIDIR; yoklugunda yazmak, o ana kadarki her\n"
              "  degisikligi olculemez kilar. Yazan komutlar DURUR.\n"
              "  Yol: dosyayi surum kontrolunden/yedekten geri al.\n"
              "  Gercekten kaybolduysa bu bir VERI KAYBIDIR; arac onu 'onarmaz'."
              % RC_AD)
    if os.path.isfile(y.zincir):
        with open(y.zincir, encoding="utf-8", errors="replace") as f:
            if not f.read().strip():
                oldur("_ZINCIR.jsonl BOS — genesis halkasi yok.\n"
                      "  Bos bir zincirin uzerine YAZMAK, o ana kadarki tahrifi mesru\n"
                      "  gosterir; bu yuzden yazan komutlar DURUR.\n"
                      "  Once olc: python hafiza.py kapi   (H0 bulgusunu oku)\n"
                      "  Sonra: zinciri yedekten geri al ya da elle incele.")
        return
    if True:
        oldur("_ZINCIR.jsonl YOK ama proje KURULU (_CIPA.json duruyor).\n"
              "  Silinmis bir zincirin uzerine yeni halka yazmak, o ana kadarki her\n"
              "  tahrifi MESRU gosterir; bu yuzden yazan komutlar DURUR.\n"
              "  Yol: dosyayi surum kontrolunden/yedekten geri al.\n"
              "  Denetim izi gercekten kaybolduysa bu bir VERI KAYBIDIR ve arac onu\n"
              "  'onarmaz'. Kaybi kabul edip yeniden baslamak SENIN kararindir; bunu\n"
              "  hafiza dosyasina ELINLE yazip yeni bir dizinde kurmak zorundasin.\n"
              "  (Bu mesaj bilerek bir 'kurtarma komutu' TARIF ETMEZ: tarif edilen her\n"
              "  kacamak, kapinin engellemek icin var oldugu seyi kolaylastirir.)")

def zincir_on_kontrol(y, rc=None):
    """BAGIMSIZ DENETIM: bozuk bir zincirde `derle` ONCE canliyi yaziyor, fragmani
    arsive tasiyor, SONRA zincir_halka icinde oluyordu — yarim is + muhursuz durum.
    Yazan her komut, ISE BASLAMADAN zincirin okunabilirligini dogrular."""
    yol_on_kontrol(y, dizinler=(y.h, y.gunluk, y.gunluk_ars, y.kararlar),
                   dosyalar=_korunacak_dosyalar(y, rc))
    if not os.path.isdir(y.h):
        oldur("HAFIZA DIZINI YOK: %s\n"
              "  Kurulum eksik ya da dizin silinmis. Once: python hafiza.py kur --kok=<dizin>\n"
              "  (Devralinmis projede: python hafiza.py devral --kok=<dizin>)" % y.h)
    zincir_butunlugu_sart(y)                    # B-1 + kardesi (silinmis zincir)
    if os.path.isfile(y.zincir):
        jsonl_yukle(y.zincir, ["halka"])        # bozuksa temiz hatayla DURUR

def _bos_ad(dizin, ad, *ayrica):
    """FABLE Y-7: fragman logu APPEND-ONLY olmali. Ayni-dakika + ayni-konu ikinci fragman,
    hem gunluk/'te hem ARSIVDE cakisabilir; ikisine de bakilir. '-2', '-3' eki verilir."""
    kok_ad, uzanti = os.path.splitext(ad)
    dizinler = [dizin] + [d for d in ayrica if d]
    aday, n = ad, 2
    while any(os.path.exists(os.path.join(d, aday)) for d in dizinler):
        aday = "%s-%d%s" % (kok_ad, n, uzanti)
        n += 1
        if n > 9999:
            oldur("fragman adi cakismasi cozulemedi: " + ad)
    return aday

def tamsayi(deger, ad, en_az=None):
    """CLI/defter kaynakli tamsayiyi ValueError traceback'i vermeden cozer."""
    try:
        n = int(str(deger).strip())
    except (TypeError, ValueError):
        oldur("%s bir TAM SAYI olmali (verilen: %r)" % (ad, deger))
    if en_az is not None and n < en_az:
        oldur("%s en az %d olmali (verilen: %d)" % (ad, en_az, n))
    return n

# ---------------------------------------------------------------- yollar

def _yol(kok, rel):
    """BAGIMSIZ DENETIM (yanlis-pozitif): .hafizarc dogrulamasi TERS BOLUYU kabul
    ediyordu (`..` kontrolu \\ ve / ikisini de bakiyor) ama yol kurulumu yalniz "/"
    ile boluyordu -> Windows tarzi "arsiv\\hafiza" dogrulamadan gecip sonra
    FileNotFoundError uretiyordu. Iki ayrac da burada normallestirilir."""
    parcalar = [x for x in rel.replace("\\", "/").split("/") if x not in ("", ".")]
    return os.path.join(kok, *parcalar) if parcalar else kok

class Y:
    def __init__(self, kok, rc):
        self.kok = kok
        self.canli = _yol(kok, rc["canli"])
        self.kural = _yol(kok, rc["kural_evi_dosya"])
        self.h = _yol(kok, rc.get("hafiza_dizini", "arsiv/hafiza"))
        _IZ_KOK[0] = kok            # B4-5: iz hedefi projeye baglanir
        _IZ_DIZIN[0] = self.h
        self.gunluk = os.path.join(kok, "gunluk")
        self.gunluk_ars = os.path.join(self.h, "gunluk")
        self.kararlar = os.path.join(kok, "kararlar")
        self.plan = os.path.join(kok, "SAKLAMA_PLANI.md")
        self.konular = os.path.join(kok, "KONULAR.md")
        self.snap = os.path.join(self.h, "_KAYNAK.md")
        self.cipa = os.path.join(self.h, "_CIPA.json")
        self.zincir = os.path.join(self.h, "_ZINCIR.jsonl")
        self.tasinma = os.path.join(self.h, "_TASINMA.jsonl")
        self.duzelt = os.path.join(self.h, "_DUZELTMELER.json")
        self.yeni = os.path.join(self.h, "_YENI_SATIRLAR.txt")
        self.kova = os.path.join(self.h, "_KOVA.json")
        self.korunan = os.path.join(self.h, "_KORUNAN.json")

def arsiv_dosyalari(kok, y, rc):
    """H1 birlesimine giren TUM arsiv dosyalari: v2'nin kendi HAFIZA_*.md'leri
    + devralinan eski arsivler (ek_arsiv_dosyalari)."""
    out = [os.path.join(y.h, f) for f in sorted(os.listdir(y.h))
           if re.match(r"^HAFIZA_.*\.md$", f)] if os.path.isdir(y.h) else []
    for rel in rc.get("ek_arsiv_dosyalari", []):
        p = os.path.join(kok, *rel.split("/"))
        if os.path.isfile(p) and p not in out:
            out.append(p)
    return out


DEFTERLER = ["_CIPA.json", "_TASINMA.jsonl", "_DUZELTMELER.json",
             "_YENI_SATIRLAR.txt", "_KOVA.json", "_KORUNAN.json"]

# FABLE Y-5: politika dosyalari hicbir butunluk kapisinin kapsaminda DEGILDI.
# `.hafizarc`'i gevsetmek (kural_isaretleri=[] , tavan_kb=99999) butun kapilari
# susturuyordu ve zincir bunu gormuyordu. Artik zincir yukune giriyorlar.
POLITIKA_DOSYALARI = [RC_AD, "KONULAR.md", "SAKLAMA_PLANI.md"]

# ---------------------------------------------------------------- zincir

def zincir_halka(y, tur, gerekce, ek=None):
    """Defterlerin o anki durumunu halka olarak zincire ekler."""
    onceki = "GENESIS"
    if os.path.isfile(y.zincir):
        # Y-3: bozuk son halka burada ham traceback veriyordu; artik temiz hata.
        kayitlar = jsonl_yukle(y.zincir, ["halka"])
        if kayitlar:
            onceki = kayitlar[-1]["halka"]
    yuk = {}
    for d in DEFTERLER:
        p = os.path.join(y.h, d)
        yuk[d] = sha_dosya(p) if os.path.isfile(p) else "-"
    yuk["_KAYNAK.md"] = sha_dosya(y.snap) if os.path.isfile(y.snap) else "-"
    for pd in POLITIKA_DOSYALARI:
        pp = os.path.join(y.kok, pd)
        yuk["politika:" + pd] = sha_dosya(pp) if os.path.isfile(pp) else "-"
    kayit = {"t": _dt.datetime.now().isoformat(timespec="seconds"),
             "tur": tur, "gerekce": gerekce, "yuk": yuk, "onceki": onceki}
    if ek:
        kayit["ek"] = ek
    # Fable Bulgu 2: gerekce/tur/zaman/ek HASH'E GIRMIYORDU -> denetim izi izsiz tahrif
    # edilebiliyordu. Artik halka, kaydin TAMAMINI (halka alani haric) kapsar.
    kayit["halka"] = sha(onceki + json.dumps({k: v for k, v in kayit.items() if k != "halka"},
                                             sort_keys=True, ensure_ascii=False))
    with open(y.zincir, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(kayit, ensure_ascii=False) + "\n")
    return kayit["halka"]

def zincir_dogrula(y):
    hata = []
    if not os.path.isfile(y.zincir):
        return ["_ZINCIR.jsonl YOK — defterler cipasiz"]
    sat = [s for s in oku(y.zincir).split("\n") if s.strip()]
    # ===== FABLE 3. TUR · B-1 [YUKSEK] =====================================
    # Zincirin SILINMESI yakalaniyordu, 0 BAYTA INMESI yakalanmiyordu:
    # bos dosyada dongu hic donmuyor, `son` None kaliyor ve defter-SHA
    # karsilastirmasi TUMDEN atlaniyordu -> beyansiz defter tahrifi "saglam"
    # sayiliyor, ardindan `muhur` onu KALICI olarak akliyordu. Yani
    # "denetim izi izsiz tahrif edilemez" vaadi tek bir truncate ile cokuyordu.
    # Mesru bir projede bos zincir IMKANSIZDIR: `kur`/`devral` daima genesis
    # halkasini yazar. Dolayisiyla bos zincir = kismi yazma / cokme / kasit.
    if not sat:
        return ["_ZINCIR.jsonl BOS — genesis halkasi yok (kismi yazma ya da tahrif "
                "suphesi). Defter-SHA dogrulamasi YAPILAMIYOR; bu hal 'saglam' "
                "SAYILMAZ. Yedekten geri al ya da zinciri elle incele."]
    # Ilk halka gercekten genesis mi? Bastan N halka kesilirse (onceki bagi
    # 'GENESIS' olmayan bir halkayla baslarsa) bunu ayrica soyle.
    try:
        _ilk = json.loads(sat[0])
        if isinstance(_ilk, dict) and _ilk.get("onceki") != "GENESIS":
            hata.append("zincir GENESIS ile BASLAMIYOR (ilk halkanin onceki='%s') — "
                        "zincirin BASI kesilmis olabilir" % str(_ilk.get("onceki"))[:24])
    except ValueError:
        pass                      # bozuk JSON asagidaki dongude zaten raporlanir
    onceki = "GENESIS"
    son = None
    _onceki_t = None                          # B-11: halka zamanlarinin monotonlugu
    for i, s in enumerate(sat, 1):
        # Y-3: burada oldur() KULLANILMAZ — bu bir KAPI olcumudur, bulgu dondurur.
        try:
            k = json.loads(s)
        except Exception:
            hata.append("zincir halka %d bozuk JSON" % i)
            return hata
        if not isinstance(k, dict):
            hata.append("zincir halka %d bir nesne degil (%s) — defter tahrif edilmis"
                        % (i, type(k).__name__))
            return hata
        bek = sha(onceki + json.dumps({kk: vv for kk, vv in k.items() if kk != "halka"},
                                      sort_keys=True, ensure_ascii=False))
        if "halka" not in k:
            hata.append("zincir halka %d ALANSIZ ('halka' yok) — kayit tahrif edilmis" % i)
        elif k.get("halka") != bek:
            hata.append("zincir halka %d KIRIK (yeniden yazim suphesi)" % i)
        if k.get("onceki") != onceki:
            hata.append("zincir halka %d onceki-baglantisi KIRIK" % i)
        # FABLE 3. TUR · B-11: halkanin `t` alani hash'e giriyor (2. tur duzeltmesi)
        # ama MESRUIYETI hic olculmuyordu: son halkanin t'sini gelecege alip hash'i
        # yeniden hesaplamak H0'dan gecerdi. Zaman, denetim izinin bir parcasidir:
        # gelecege gidemez ve GERIYE akamaz.
        _t = k.get("t")
        if isinstance(_t, str) and _t:
            try:
                _td = _dt.datetime.fromisoformat(_t.replace("Z", "+00:00"))
            except ValueError:
                hata.append("zincir halka %d zaman damgasi cozulemedi ('%s')" % (i, _t[:24]))
            else:
                # IC DENETIM (O-1): saat dilimli (aware) bir `t`, naive now() ile
                # karsilastirilinca TypeError atiyor ve KAPI HIC HUKUM VEREMIYORDU.
                # Zincir anahtarsiz oldugu icin yazma erisimi olan biri tek halkaya
                # '+03:00' koyup kapiyi tumden felce ugratabilirdi. Yerel saate cevir.
                if _td.tzinfo is not None:
                    _td = _td.astimezone().replace(tzinfo=None)
                # 2 GUNLUK pay: saat dilimi yayilimi UTC-12..UTC+14 = 26 SAAT,
                # yani 1 gun YETMEZ (paylasilan bir depoda yanlis-pozitif uretirdi).
                if _td > _dt.datetime.now() + _dt.timedelta(days=2):
                    hata.append("zincir halka %d zaman damgasi GELECEKTE (%s) — "
                                "halka tahrif edilmis ya da saat bozuk" % (i, _t[:19]))
                if _onceki_t is not None and _td < _onceki_t - _dt.timedelta(days=2):
                    hata.append("zincir halka %d zaman damgasi GERIYE akiyor (%s < %s) — "
                                "halka yeniden yazilmis olabilir"
                                % (i, _t[:19], _onceki_t.isoformat(timespec="seconds")[:19]))
                _onceki_t = _td
        # 'halka' yoksa hasari TEK halkaya hapset: dogru degeri kullan, sonrakiler
        # kendi baslarina olculsun (yoksa tek eksik alan butun zinciri sahte-kirmizi yapar).
        onceki = k.get("halka") or bek
        son = k
    if son:
        yukum = son.get("yuk")
        if not isinstance(yukum, dict):
            hata.append("zincir son halkada 'yuk' yok/bozuk — defter SHA'lari olculemiyor")
            yukum = {}
        _son_t = None
        _st = son.get("t")
        if isinstance(_st, str) and _st:
            try:
                _son_t = _dt.datetime.fromisoformat(_st.replace("Z", "+00:00"))
                if _son_t.tzinfo is not None:
                    _son_t = _son_t.astimezone().replace(tzinfo=None)
            except ValueError:
                _son_t = None
        _gec = []
        for d, h in yukum.items():
            p = (os.path.join(y.kok, d.split(":", 1)[1]) if d.startswith("politika:")
                 else os.path.join(y.h, d))
            simdi = sha_dosya(p) if os.path.isfile(p) else "-"
            if simdi != h:
                hata.append("defter MUHURSUZ degismis: %s (muhurle: hafiza.py muhur \"gerekce\")" % d)
            elif _son_t is not None and os.path.isfile(p):
                # IC DENETIM (O-2): zincir ANAHTARSIZDIR — yazma erisimi olan biri
                # `yuk`u guncelleyip `halka`yi YENIDEN HESAPLAYABILIR ve hash denetimi
                # bunu goremez (mimari sinir; belgede yaziyor). Ama KULLANILMAYAN bir
                # kanit vardi: dosyanin mtime'i son halkanin t'sinden SONRAYSA, o dosya
                # muhurlendikten SONRA degismis ve halka geriye donuk yeniden yazilmis
                # demektir. Bu, yeniden-hesaplamayi TEK BASINA kanitlamaz ama en yaygin
                # kiligini gorunur kilar. Tolerans 2 gun (saat dilimi/kayma).
                try:
                    _mt = _dt.datetime.fromtimestamp(os.path.getmtime(p))
                except OSError:
                    continue
                if _mt > _son_t + _dt.timedelta(days=2):
                    _gec.append((d, _mt))
        if _gec:
            # KANIT GUCUNE GORE AYIR — yoksa KLON/ZIP yanlis-pozitifi uretir:
            # `git clone` ya da zip acmak TUM mtime'lari "simdi"ye ceker; halka t'si
            # eski kalir ve butun defterler sahte-kirmizi yanardi. Bu, Fable 1. turda
            # H14'te bulunan sinifin ta kendisi — ayni tuzaga ikinci kez dusmuyoruz.
            # git VARSA: dosya gercekten KIRLI mi diye sor (gercek delil).
            # git YOKSA: mtime tek basina kirmizi yakmak icin YETMEZ -> OLCEMIYORUM.
            # IC DENETIM (B-5): ilk halim git "KIRLI" diyorsa FAIL veriyordu. Ama
            # defterler `derle` sonrasi commit edilmedigi icin ZATEN daima kirlidir;
            # yani teyit HICBIR kanit gucu tasimiyordu ve dedektor saf
            # "mtime > halka_t" haline dusuyordu. Olculdu: dosyayi BIREBIR AYNI
            # baytlarla yeniden kaydetmek (editor, senkron, cp) kapiyi kirmiziya
            # cekiyordu — asilsiz tahrif suclamasi. mtime TEK BASINA hicbir zaman
            # hukum degildir; her zaman ISARET (OLCEMIYORUM) olarak raporlanir.
            hata.append("~%d defterin mtime'i son halkadan YENI ama SHA'si tutuyor "
                        "(%s). Bu, halkanin geriye donuk yeniden hesaplandigina ISARET "
                        "OLABILIR; ama dosyayi ayni icerikle yeniden kaydetmek, klon, "
                        "zip ya da senkron da mtime tazeler. TEK BASINA HUKUM DEGILDIR. "
                        "Suphe duyuyorsan surum kontrolune bak; bilincliyse: "
                        "hafiza.py muhur \"...\""
                        % (len(_gec), ", ".join(d for d, _ in _gec[:3])))
    return hata

# ---------------------------------------------------------------- blok/fragman

# SATIR BASINA CIPALI. Bagimsiz denetimin ucuncu turunun dersi: ayni dosyada IKI FARKLI
# "blok satiri" tanimi vardi (biri satirin herhangi bir yerinde arar, digeri satir basina
# bakar) ve bu ayrisma tam da 1. turdaki sessiz-gizleme kusurunu uretiyordu. Bu duzende
# gercek blok isareti HER ZAMAN satir basindadir (`derle` ve `bloklastir` boyle yazar);
# satir ortasindaki ya da girintili bir isaret bir ORNEKTIR, blok degildir. Tek tanim,
# tek davranis: kod citi girintisi gibi kirilgan sezgilere gerek kalmaz.
BLOK_BAS = re.compile(r"^<!--\s*blok\s+(.*?)-->")
BLOK_SON = re.compile(r"^<!--\s*/blok\s*-->")

def oznitelik_coz(s):
    d = {}
    for m in re.finditer(r'(\w+)=("([^"]*)"|(\S+))', s):
        d[m.group(1)] = m.group(3) if m.group(3) is not None else m.group(4)
    return d

KOD_CITI = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
KOD_ICI = re.compile(r"`[^`\n]*`")

def _cit(s):
    """Bir satir KOD CITI mi? (kar, uzunluk, bilgi_metni) ya da None.

    BAGIMSIZ DENETIM 2. TUR:
      - Girinti siniri 3'ten 8'e cikarildi: CommonMark'ta LISTE ICINDEKI cit girintilidir
        ve eski sinir onu gormuyordu -> belge ornegi GERCEK blok sanilip `derle`
        gercek icerigi ornegin ICINE yaziyordu. Fazladan gizlemek zararsizdir cunku
        gizlenen her gercek blok satiri `gizli_blok_satirlari` ile RAPORLANIR.
      - Ayni isaret satirin devaminda TEKRAR geciyorsa (```kod```) bu bir cit degil,
        SATIR ICI koddur; eskiden cit sayilip "KAPANMAMIS KOD CITI" yanlis-pozitifi
        uretiyordu."""
    m = KOD_CITI.match(s)
    if not m or len(m.group(1)) > 8:
        return None
    kar, uz, kuyruk = m.group(2)[0], len(m.group(2)), m.group(3)
    if kar * 3 in kuyruk:                 # ```kod``` — satir ici kod
        return None
    return kar, uz, kuyruk

def kod_disi(L):
    """Markdown KOD bolgelerini bosaltilmis satir listesi dondurur (satir sayisi korunur).

    FABLE Y-8: `<!-- blok konu="x" -->` gibi ORNEK satirlar gercek blok saniliyordu;
    bu duzenin kendi belgeleri bu sozdizimini gosterdigi icin meta-projede yanlis-pozitif.

    BAGIMSIZ DENETIM (2. tur) — ilk uygulamam KIRILGANDI: cit sayisini tek/cift
    saymak yetmiyordu. CommonMark kurallari uygulanir:
      - acilis citi <=3 bosluk girintili olabilir; ~~~ ve ``` AYRI cit turleridir,
      - kapanis citi AYNI karakterden ve EN AZ acilis kadar uzun olmali, bilgi metni almaz,
      - acilis citinden UZUN olmayan ic citler kod icinde kalir (ic ice ornekler).
    Yine de sozdizimi tam degildir; bu yuzden GIZLENEN blok satirlari ayrica sayilir
    (`gizli_blok_satirlari`) ve H10 bunu RAPORLAR — sessiz gizleme MUMKUN DEGIL."""
    out, acik = [], None       # acik = (karakter, uzunluk)
    for s in L:
        m = _cit(s)
        if m:
            kar, uz, kuyruk = m
            if acik is None:
                acik = (kar, uz)
                out.append(""); continue
            if kar == acik[0] and uz >= acik[1] and not kuyruk.strip():
                acik = None
                out.append(""); continue
            # acik bir citin icindeki farkli/kisa cit: kod icerigidir
            out.append(""); continue
        out.append("" if acik is not None else KOD_ICI.sub("", s))
    return out

def gizli_blok_satirlari(L):
    """Kod bolgesi yuzunden OLCUM DISI kalan gercek blok-sozdizimi satirlari.

    Kritik: 'cit sayisi cift, demek ki guvendeyiz' YANLISTI (denetimde olculdu:
    iki ayri fragmandaki birer cit, aralarindaki GERCEK blogu gizliyordu ve
    kapi sessiz kaliyordu). Dogru olcum sayma degil, KARSILASTIRMADIR:
    ham metinde blok isareti olup kod-disi metinde OLMAYAN her satir gizlenmistir."""
    Lk = kod_disi(L)
    gizli = []
    for i, s in enumerate(L, 1):
        ham = bool(BLOK_BAS.search(s) or BLOK_SON.search(s))
        gor = bool(BLOK_BAS.search(Lk[i - 1]) or BLOK_SON.search(Lk[i - 1]))
        if ham and not gor:
            gizli.append((i, s.strip()[:80]))
    return gizli

GIRINTILI_ISARET = re.compile(r"^[\s\ufeff\u200b\u00a0]+<!--\s*/?\s*blok\b")

def girintili_isaretler(L):
    """Sutun 0'da OLMAYAN blok-benzeri isaretler.

    BAGIMSIZ DENETIM 4. TUR (YUKSEK): sozdizimini sutun 0'a cipalamak iki tanim
    sorununu cozdu ama YENI bir sessizlik acti — DEVRALINAN, elle bakilmis bir
    hafizada isaretler girintiliyse hicbir yerde blok sayilmiyor, `derle` mevcut
    blogu bulamiyor ve IKINCI blok doguyordu; kapi yesildi. Gizleme olcumu
    "ham != kod_disi" karsilastirmasina dayandigi icin bunu goremiyordu.
    Bu yuzden AYRI bir olcum: girintili isaret VARSA soylenir."""
    return [(i, s.rstrip()[:80]) for i, s in enumerate(L, 1) if GIRINTILI_ISARET.match(s)]

def gizli_konu_cakismasi(L):
    """Gizlenen bloklardan HANGILERI gorunur bir blokla AYNI konuyu tasiyor?

    Ayrim onemli: kod citi icindeki bir ornek zararsizdir (belge). TEHLIKELI olan,
    gizlenen blogun konusunun CANLIDA da bulunmasidir — o zaman H10'un olctugu
    "bir konu icin tek blok" kurali sessizce delinmis olur. Ilk tur bulgusu buydu."""
    Lk = kod_disi(L)
    gorunen = set()
    for s in Lk:
        m = BLOK_BAS.search(s)
        if m:
            gorunen.add(oznitelik_coz(m.group(1)).get("konu"))
    cakisan = []
    for i, s in enumerate(L, 1):
        m = BLOK_BAS.search(s)
        if m and not BLOK_BAS.search(Lk[i - 1]):
            k = oznitelik_coz(m.group(1)).get("konu")
            if k in gorunen:
                cakisan.append((i, k))
    return cakisan

def kod_citi_dengesiz(L):
    """Kapanmamis acilis citi kaldi mi? (kod_disi ile AYNI kurallari kullanir)"""
    acik = None
    for s in L:
        m = _cit(s)
        if m:
            kar, uz, kuyruk = m
            if acik is None:
                acik = (kar, uz)
            elif kar == acik[0] and uz >= acik[1] and not kuyruk.strip():
                acik = None
    return acik is not None

def canli_bloklar(y):
    """[(bas_satir_no, son_satir_no, oznitelikler)] — 1 tabanli, kapsayici."""
    L = kod_disi(satirlar(y.canli))
    out, acik = [], None
    for i, s in enumerate(L, 1):
        m = BLOK_BAS.search(s)
        if m:
            acik = (i, oznitelik_coz(m.group(1)))
            continue
        if BLOK_SON.search(s) and acik:
            out.append((acik[0], i, acik[1]))
            acik = None
    return out

FM = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)

def fragman_coz(p):
    t = oku(p)
    m = FM.match(t)
    if not m:
        return None, t
    meta = {}
    for line in m.group(1).split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2)

# ---------------------------------------------------------------- ADR

ADR_AD = re.compile(r"^(\d{4})-[a-z0-9-]+\.md$")

def adr_listesi(y):
    out = []
    if not os.path.isdir(y.kararlar):
        return out
    for f in sorted(os.listdir(y.kararlar)):
        m = ADR_AD.match(f)
        if not m:
            continue
        meta, govde = fragman_coz(os.path.join(y.kararlar, f))
        out.append({"no": int(m.group(1)), "dosya": f, "meta": meta or {}, "govde": govde})
    return out

# ---------------------------------------------------------------- sablonlar

SAB_CANLI = """# {ad} — CANLI HAFIZA
> Bu dosya bir SNAPSHOT'tır: gunluk/ fragmanlarından ve kararlar/ dosyalarından TÜRETİLİR.
> Her oturum başında OKU. Kaynak değil, özet olduğu için buraya YENİ BİLGİ yazılmaz —
> önce `hafiza.py not`, sonra `hafiza.py derle`.
> Son guncelleme: {t} · Tavan: {tavan} KB

## DEVRALAN MODELE İLK TALİMAT
<!-- blok konu="acilis-protokolu" guncel="{t}" kaynak="-" sahip="hafiza-kur" -->
1. Bu dosyayı baştan sona oku. Sohbet geçmişini hafıza sayma.
2. `hafiza.py kapi` koş. YEŞİL görmeden işe BAŞLAMA.
3. `git --no-optional-locks status --porcelain` temiz mi bak.
4. SONRAKİ ADIM'daki ilk işten devam et.
5. Kod/içerik yazmadan ÖNCE tasarımı işaretlenebilir şıklarla sun; kapsamı onaylat.
6. Her büyük adım sonunda `hafiza.py not` ile fragman yaz (checkpoint).
7. Oturum kapanırken: `hafiza.py derle` → `hafiza.py kapi` → devir notu.
<!-- /blok -->

## GÜNCEL DURUM
<!-- blok konu="genel-durum" guncel="{t}" kaynak="-" sahip="hafiza-kur" -->
- (boş — ilk fragmanı yaz: hafiza.py not --konu genel-durum --tur durum)
<!-- /blok -->

## SONRAKİ ADIM
<!-- blok konu="sonraki-adim" guncel="{t}" kaynak="-" sahip="hafiza-kur" -->
- (boş)
<!-- /blok -->

## AÇIK KARARLAR / BLOKERLER
<!-- blok konu="acik-kararlar" guncel="{t}" kaynak="-" sahip="hafiza-kur" -->
- (boş)
<!-- /blok -->

## SABİT ÇERÇEVE (nadiren değişir)
> Kalıcı kuralların EVİ burasıdır. Bir kural başka bölümde yaşarsa rotasyona girer ve
> bir sonraki temizlikte görünmez olur (H7 bunu yakalar).

## KIRMIZI ÇİZGİLER / AÇIK KAPILAR
> Asla ihlal edilmeyecekler + bilinçli olarak açık bırakılanlar.

## KARAR GÜNLÜĞÜ (en yeni en üstte)
> Burada yalnızca ÖZET + karar dosyasına LİNK durur. Gerekçe kararlar/ içinde yaşar.

## ARŞİV DİZİNİ
"""

SAB_PLAN = """# SAKLAMA PLANI (retention schedule)
> Emeklilik kararı BOYUTA göre değil DEĞERE göre verilir; ve ANINDA değil ÖNCEDEN.
> Arşivcilerin kuralı: karar belge belge değil, SERİ düzeyinde ve peşinen verilir.
> Az sayıda geniş kova tut ("big bucket") — 50 ince seri yönetilemez.

| Seri | Tetikleyici | Saklama | Tasfiye eylemi |
|---|---|---|---|
| KIRMIZI ÇİZGİ / kalıcı kural | — | süresiz | ASLA emekli olmaz (H7 korur) |
| KARAR (ADR) | yerine geçildiğinde | süresiz | `kararlar/` içinde KALIR; yalnız `durum` alanı güncellenir |
| GÜNCEL DURUM | her derleme | 1 sürüm | üzerine yazılır; önceki hâli karar günlüğüne özetlenir |
| TUR BELGESİ (gorev/test/kanit/bulgu) | tur kapanınca | süresiz | `arsiv/<tur>/` altına TAŞINIR (silinmez) |
| OTURUM FRAGMANI | derlendiğinde | süresiz | `arsiv/hafiza/gunluk/` altına TAŞINIR |
| CANLI HAFIZA BLOĞU | aynı konuda yeni blok gelince | süresiz | `hafiza.py emekli` ile arşive TAŞINIR (byte-birebir) |
| GEÇİCİ / SCRATCH | iş bitince | 0 | SİLİNEBİLİR — tek istisna budur ve adı açıkça geçici olmalıdır |

## Kural
Bu tabloda KARŞILIĞI OLMAYAN bir dosya türü üretilirse, önce bu tabloya satır eklenir.
"Plansız seri" H13 kapısını kırar.
"""

SAB_KONULAR = """# KONULAR (anahtar sözlüğü)
> Canlı hafızadaki her blok bir `konu` taşır. Kural: BİR KONU İÇİN CANLIDA EN FAZLA BİR BLOK.
> Aynı konuda ikinci blok gelirse eskisi emekli edilir (Kafka log-compaction mantığı:
> "her anahtar için son değeri tut"). Böylece "eski ama tek" bilgi kaybolmaz,
> "yeni ama tekrarlanmış" bilgi birikmez.
> Konu EKLEMEK serbest; SİLMEK yasak (silinen konu adı geri kullanılamaz).

| konu | ne anlatır |
|---|---|
| acilis-protokolu | oturum başlangıç adımları |
| genel-durum | projenin bugünkü hâli |
| sonraki-adim | sıradaki iş |
| acik-kararlar | bekleyen kararlar / blokerler |
"""

SAB_ADR = """---
no: {no:04d}
baslik: {baslik}
durum: onerildi
tarih: {t}
konu: {konu}
yerini-aldigi: {yerini}
yerine-gecen: -
---

# {no:04d} — {baslik}

## Bağlam
(Hangi problem? Hangi kısıt? Neden şimdi?)

## Karar
(Etken cümle, birinci çoğul: "... yapacağız.")

## Değerlendirilen alternatifler
| Seçenek | Artı | Eksi | Neden seçilmedi |
|---|---|---|---|

## Bedeller (consequences)
(Bu kararın bize NEYE mal olduğu — olumlu ve olumsuz. Boş bırakma; bedelsiz karar yoktur.)

## Doğrulama
(Bu kararın TUTTUĞU nasıl ölçülür? Hangi test/komut/gözlem? Ölçülemezse bunu yaz.)
"""

SAB_RC = """{{
  "surum": "{s}",
  "ad": "{ad}",
  "canli": "PROJE_HAFIZA.md",
  "kural_evi_dosya": "CLAUDE.md",
  "tavan_kb": 60,
  "bayatlik_gun": 30,
  "zorunlu_bolumler": ["## GUNCEL DURUM", "## SONRAKI ADIM", "## ACIK KARARLAR",
                       "## SABIT CERCEVE", "## KIRMIZI CIZGILER", "## KARAR GUNLUGU",
                       "## ARSIV DIZINI"],
  "kural_evi_bolumleri": ["## SABIT CERCEVE", "## KIRMIZI CIZGILER"],
  "kural_isaretleri": ["PAZARLIKSIZ", "MUTLAK KURAL", "KIRMIZI CIZGI", "ASLA"],
  "arsiv_turleri": ["gorev", "test", "kanit", "bulgu", "tasarim", "taslak"],
  "kanonik_artefakt": ""
}}
"""

# ---------------------------------------------------------------- kur


# ------------------------------------------- cmd_kur BOLMESI (FAZ C)
# `cmd_kur` (91 satir, CC 27) YEDI parcaya bolundu; ince `cmd_kur` en sona konur.
# Etki eksenleri ASAGIDA ELLE YAZILMADI — uretec her kosumda AST ile OLCUP
# buraya yazar. Beyan uretilir, dolayisiyla bayatlayamaz.
#
#   _kur_on_kontrol    OLUM
#   _kur_rc            DISK,OLUM~
#   _kur_kilit         DISK,OLUM~
#   _kur_dizinler      DISK
#   _kur_dosyalar      DISK,OLUM~
#   _kur_halka         DISK
#   _kur_rapor         CIKTI
#
#   DISK  diske yaziyor   CIKTI  stdout'a basiyor   OLUM  `oldur` (~ = bir
#   seviye derin: govdesinde `oldur` gecen bir fonksiyonu cagiriyor)
#
# TEK RAPORCU: CIKTI ekseni yalniz `_kur_rapor`da. INCE EBEVEYN: bolmeden
# sonra `cmd_kur` govdesinde dogrudan DISK/CIKTI/OLUM cagrisi YOKTUR.
# Esdegerlik ETKI IMZASI ile olculur (faz0/cmd_kur_bolme_mutanti.py):
# dokuz hal icin (exit, stdout, disk agaci) uclusu bolme oncesi=sonrasi.


def _kur_on_kontrol(a):
    _asistan_coz(a)                             # P3: bilinmeyen anahtar exit 2, HICBIR yazimdan once
    kok = os.path.abspath(a.kok or os.getcwd())
    if not os.path.isdir(kok):
        oldur("kok yok: " + kok)
    _asistan_yazilabilir(kok)                   # P3.1 K4: yazilabilirlik yazimdan ONCE
    # Fable Bulgu 5: belge "mevcut sistemde kur KOSMA" diyordu ama arac kendini korumuyordu.
    # Artik v1 izleri kod seviyesinde taranir ve `kur` DURUR.
    izler = []
    eski_h = os.path.join(kok, "arsiv", "hafiza")
    if os.path.isdir(eski_h):
        izler = [f for f in os.listdir(eski_h)
                 if re.match(r"^_KAYNAK.*\.md$|^_ZINCIR\.jsonl$|^HAFIZA_.*\.md$|^_KOVA\.json$", f)]
    if izler and not os.path.isfile(os.path.join(kok, RC_AD)):
        oldur("Bu projede ZATEN bir hafiza sistemi var (%s: %s).\n"
              "  `kur` onu BOZAR (zincire yabanci halka ekler, ikinci cipa dogurur).\n"
              "  Dogru komut: python hafiza.py devral --kok=\"%s\""
              % (_rel(eski_h, kok), ", ".join(sorted(izler)[:4]), kok))
    return kok


def _kur_yabanci_defter_kontrolu(a, kok):
    """BASKA bir aracin defteri varken `kur` DURUR (6 Eyl 2026, DOGFOOD BULGUSU).

    Eski `_kur_on_kontrol` YALNIZ hafiza-kur'un KENDI v1 izlerini ariyordu
    (`arsiv/hafiza/` altinda `_KAYNAK*.md` · `_ZINCIR.jsonl` · `HAFIZA_*.md` ·
    `_KOVA.json`). BASKA aracin defterini HIC gormuyordu. OLCULDU: `CLAUDE.md` +
    `DURUM.md` tasiyan taze bir git deposunda `kur` UYARISIZ kostu, exit 0 verdi
    ve yeni bir canli hafiza acti — IKINCI DEFTER dogdu. `SKILL.md` §2 "mevcut
    hafiza sistemi olan projede `kur` KOSMA" diyordu: BELGE uyariyordu, KOD
    zorlamiyordu. Bu, projenin kendi "talimat bir tavsiyedir, kod deterministiktir"
    dersinin bir vakasidir.

    KAPSAM BILINCLI OLARAK GENIS: `devir_rolu()`nun tanidigi HER rol durdurur,
    yalniz `canli`/`kural_evi` degil. Gerekce: `DURUM.md` (gunluk) ya da
    `memory-bank/` (disarida) tasiyan bir projede de dogru komut `devral`dir —
    `kur` orada da ikinci defter dogurur. Tanima ve taranan yuzey `devral` ile
    AYNI iki fonksiyondan gelir (`_devir_adaylari` + `devir_rolu`); ikinci bir
    tablo YAZILMAZ, yoksa iki tanima birbirinden ayrisir.

    KURULU projede (RC_AD var) kontrol KOSMAZ: orada `kur` idempotent tazelemedir.

    KACIS: `--yine-de`. Beyanli gevseklik doktrini — kapiyi kapatmak degil,
    GIZLENEMEZ kilmak: gecis `_ZINCIR.jsonl` halkasina gerekcesiyle duser.
    """
    if os.path.isfile(os.path.join(kok, RC_AD)):
        return []
    taninan = []
    for rel in _devir_adaylari(kok):
        rol = devir_rolu(rel)
        if rol:
            taninan.append((rel, rol))
    if not taninan or getattr(a, "yine_de", False):
        return taninan
    dokum = "\n".join("    %-36s -> %s" % (r, rol) for r, rol in taninan[:8])
    if len(taninan) > 8:
        dokum += "\n    ... (%d dosya daha)" % (len(taninan) - 8)
    oldur("Bu agacta BASKA bir defter TANINDI (%d):\n%s\n"
          "  `kur` yeni bir canli hafiza acar => IKINCI DEFTER dogar. Iki defter,\n"
          "  ayrismayi olcen bir kapi olmadan bir hafta icinde IKI FARKLI GERCEK uretir.\n"
          "  Dogru sira:\n"
          "    python hafiza.py devral --kesif --kok=\"%s\"   # kuru prova, TEK BAYT yazmaz\n"
          "    python hafiza.py devral          --kok=\"%s\"\n"
          "  Yine de `kur` istiyorsan: --yine-de  (beyanli gevseklik; zincire duser)"
          % (len(taninan), dokum, kok, kok))


def _gitkeep_yaz(y):
    """B2 (Onur kilidi 4 Eki 2026, besli-paket/IS_EMRI_KUTUDAN_B1B2.md): git BOS DIZIN TASIMAZ.
    `derle` fragmanlari arsive tasiyinca `gunluk/` bos kaliyor (ADR yoksa `kararlar/` de) ve taze
    `git clone`da `kapi` ilk acilista `[H16] gunluk YOK` / `kararlar YOK` ile KIRMIZI yaniyor (OLCULDU:
    Momentum kopyasi, `git ls-files kararlar gunluk` = 0). H16'nin denetledigi DORT dizinin (kararlar ·
    gunluk · gunluk_ars · hafiza dizini) HER BIRINE bos `.gitkeep` yazilir; idempotent — var olana
    DOKUNULMAZ. YALNIZ taze `kur` (zincirin GENESIS dali) ve `devral` cagirir: mevcut kurulu projeyi
    onarmak AYRI karardir, `kapi` eksik `.gitkeep`i bulgu YAPMAZ. `arsiv/<tur>` dizinlerine YAZILMAZ
    (H13 ve devral plani o dizinlerin icini sayar). `.gitkeep` hicbir sayimda fragman/ADR/arsiv dosyasi
    sayilmaz: sayimlar `.md` / `HAFIZA_*.md` / `NNNN-*.md` suzer.
    YERLESIM: tum defterler/zincir YAZILDIKTAN SONRA cagrilir (OLCULDU: erken yazim izin hatasinda
    `.hafizarc` yazilmis YARIM kurulum birakiyor ve tekrar `kur` "VERI KAYBI" diye reddediyor) ve hata
    FATAL DEGIL — kurulum zaten tamamdir; yazilamayan dizin icin UYARI basilir. `open(..., "xb")` var
    olani EZMEZ (yaris dahil)."""
    for d in (y.kararlar, y.gunluk, y.gunluk_ars, y.h):
        try:
            with open(os.path.join(d, ".gitkeep"), "xb"):
                pass
        except FileExistsError:
            pass
        except OSError as e:
            print("UYARI: .gitkeep yazilamadi (%s): %s — taze klonda [H16] bu dizin icin YOK cikabilir"
                  % (_rel(d, y.kok), e), file=sys.stderr)


# KALEM GA (besli-paket/IS_EMRI_GITATTRIBUTES_MUHUR.md, 18 Eki 2026, Onur kilidi 23:28). OLCULDU (Windows 11, `core.autocrlf=true`): hafiza.py
# muhurlu defterleri BAYT-TAM hash'ler; git checkout LF'i CRLF'e cevirir; ayni depo ikinci kez klonlaninca `kapi` exit 1 (`[H0] CIPA BOZULDU` +
# 9x `defter MUHURSUZ degismis`) — hicbir tahrif yokken. Sinif UCUNCU kez isirdi. `kur`/`devral` kokteki `.gitattributes`'a isaretli blok yazar
# (`# hafiza-kur BASLA` ... `# hafiza-kur BITIR`); kurallar SABIT liste degil, MUHURLU KUMEDEN turetilir (`zincir_halka`nin `yuk` anahtarlari:
# DEFTERLER · _KAYNAK.md · POLITIKA_DOSYALARI; ad alani `hafiza_dizini`). Blok DISINA dokunulmaz (mevcut baytlar ONEK olarak AYNEN kalir); blok
# varsa yazilmaz. `--asistan` dosyalari muhurlu degildir (zincir yukunde YOK) => listeye GIRMEZ. Salt-okunur ya da sembolik bag `.gitattributes`
# YAZILMAZ: hal beyan edilir + elle eklenecek satirlar basilir (P3.1 K1 dersi). `kapi` ayni korumanin YOKLUGUNU H21 ile gizlenemez kilar.
_GA_AD = ".gitattributes"
_GA_BAS = "# hafiza-kur BASLA"
_GA_SON = "# hafiza-kur BITIR"
_GA_ACIKLAMA = "# muhurlu dosyalar BAYT-TAM hash'lenir; satir sonu cevrimi (core.autocrlf) onlari bozar. kur/devral yazar."
_GA_GUVENLI = re.compile(r"^[\w.+@%,=/-]+$")      # gitattributes deseni olarak OLDUGU GIBI yazilabilen yol (bosluk/glob/#/!/tirnak YOK)


def _ga_muhur_yollari(y):
    """Muhurlu kume = `zincir_halka`nin `yuk` anahtarlarinin YOL karsiliklari (+ zincirin kendisi). TEK kaynak: DEFTERLER · POLITIKA_DOSYALARI ·
    y.h/y.snap (sabit liste YOK; ad alani `hafiza_dizini`ne gore degisir). Kokten goreli, '/' ayracli."""
    yollar = [os.path.join(y.h, d) for d in DEFTERLER] + [y.snap, y.zincir]
    yollar += [os.path.join(y.kok, pd) for pd in POLITIKA_DOSYALARI]
    return [_rel(p, y.kok) for p in yollar]


def _ga_kurallar(y):
    """-> (desenler, atlanan). Arsiv dizini altindaki muhurlu yollar TEK `<dizin>/**` olur, kokteki politika dosyalari `<ad>`. Guvenle yazilamayan
    yol (bosluk/glob/ozel karakter, koke gore dis yol) `atlanan`a duser ve BEYAN edilir."""
    dizin = _rel(y.h, y.kok)
    desenler, atlanan = [], []
    for rel in _ga_muhur_yollari(y):
        d = dizin + "/**" if rel.startswith(dizin + "/") else rel
        govde = d[:-3] if d.endswith("/**") else d
        if rel == ".." or rel.startswith("../") or not _GA_GUVENLI.fullmatch(govde):
            if d not in atlanan:
                atlanan.append(d)
        elif d not in desenler:
            desenler.append(d)
    return desenler, atlanan


def _ga_blok(desenler):
    return [_GA_BAS, _GA_ACIKLAMA] + ["%s -text" % d for d in desenler] + [_GA_SON]


def _ga_hal(kok):
    """SAF (yazmaz): -> (hal, mutlak yol). hal: YAZILACAK · EKLENECEK · ZATEN VAR · YARIM BLOK · SEMBOLIK BAG · SEMBOLIK BAG (git) · DOSYA DEGIL ·
    KODLAMA · SALT-OKUNUR. `--kesif` ve yazici AYNI fonksiyonu okur."""
    p = os.path.join(kok, _GA_AD)
    bag = _asistan_bagli(kok, p)
    if bag:
        return "SEMBOLIK BAG", p
    if not os.path.lexists(p):
        return ("YAZILACAK" if os.access(kok, os.W_OK) else "SALT-OKUNUR"), p
    if _asistan_git_modu(kok, _GA_AD) == "120000":
        return "SEMBOLIK BAG (git)", p            # core.symlinks=false checkout'unda bag DUZ DOSYA gorunur (P3.1 K1)
    if not os.path.isfile(p):
        return "DOSYA DEGIL", p
    try:
        with open(p, "rb") as f:
            ham = f.read()
    except OSError:
        return "OKUNAMADI", p                     # kilitli/yetkisiz: kurulumu DUSURMEZ, hal beyan edilir (kuru prova da cokmez)
    if ham[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "KODLAMA", p
    ls = [x.strip() for x in ham.decode("utf-8-sig", "replace").splitlines()]       # UTF-8 BOM isareti gizlemez
    if _GA_BAS in ls and _GA_SON in ls and ls.index(_GA_BAS) < ls.index(_GA_SON):
        return "ZATEN VAR", p
    if _GA_BAS in ls or _GA_SON in ls:
        return "YARIM BLOK", p                    # tek isaret YA DA ters sira
    return ("EKLENECEK" if os.access(p, os.W_OK) else "SALT-OKUNUR"), p


def _ga_yaz(p, hal, blok):
    """YAZILACAK/EKLENECEK hali yazar (`_asistan_yaz_dosya` ile ayni kalip): yeni dosya `xb` (LF); mevcut dosyaya `ab` — onek bayt-birebir,
    satir sonu dosyanin baskin bicimi (LF/CRLF), BOM korunur."""
    if hal == "YAZILACAK":
        with open(p, "xb") as f:
            f.write(("\n".join(blok) + "\n").encode("utf-8"))
        return "YAZILDI"
    with open(p, "rb") as f:
        ham = f.read()
    crlf = ham.count(b"\r\n")
    lf = ham.count(b"\n") - crlf
    eol = b"\r\n" if crlf and crlf >= lf else b"\n"
    ayrac = b"" if not ham else ((b"" if ham.endswith(b"\n") else eol) + eol)
    with open(p, "ab") as f:
        f.write(ayrac + eol.join(x.encode("utf-8") for x in blok) + eol)
    return "EKLENDI"


def _ga_bildir(hal, desenler, atlanan):
    """Her hal BEYAN edilir (sessiz atlama YOK). Yazilamayan halde elle eklenecek satirlar basilir."""
    if hal in ("YAZILDI", "EKLENDI"):
        print("GITATTRIBUTES %s: %s · %d kural (%s)" % (hal, _GA_AD, len(desenler), ", ".join(desenler)))
        print("    -> %s'i COMMIT'le: klonun gorecegi koruma yalniz commit'li dosyadan gelir (kapi H21 aksini uyarir)" % _GA_AD)
    elif hal == "ZATEN VAR":
        print("GITATTRIBUTES ZATEN VAR: %s — yazilmadi" % _GA_AD)
    else:
        print("GITATTRIBUTES %s: %s — yazilmadi; muhurlu dosyalar satir sonu cevriminden KORUNMUYOR. Elle ekle:" % (hal, _GA_AD))
        for d in desenler:
            print("    %s -text" % d)
    for rel in atlanan:
        print("GITATTRIBUTES ATLANDI: %s — desen guvenle yazilamaz (bosluk/ozel karakter); elle `-text` ekle" % rel)


def _gitattributes_uygula(y):
    """`kur`/`devral`: muhurlu kume icin `.gitattributes` `-text` blogu. Liste ve hal YAZIMDAN ONCE hesaplanir; yazim hatasi FATAL DEGIL (kurulum
    zaten tamam; `_gitkeep_yaz` ile ayni): hal 'YAZILAMADI' diye beyan edilir."""
    desenler, atlanan = _ga_kurallar(y)
    hal, p = _ga_hal(y.kok)
    if hal in ("YAZILACAK", "EKLENECEK"):
        try:
            hal = _ga_yaz(p, hal, _ga_blok(desenler))
        except OSError as e:
            print("UYARI: %s yazilamadi (%s)" % (_GA_AD, e), file=sys.stderr)
            hal = "YAZILAMADI"
    _ga_bildir(hal, desenler, atlanan)


def _ga_check_attr(kok, yollar):
    """-> ({yol: text degeri}, izlenen yollar kumesi, None) | (None, None, sebep). `git check-attr -z text` + `ls-files -z` (yollar DOSYA ADI olarak,
    `--literal-pathspecs`); baska deponun ortam degiskenleri susturulur."""
    try:
        r = _adres_git(kok, "check-attr", "-z", "text", "--", *yollar, timeout=30, stdin=subprocess.DEVNULL)
        t = _adres_git(kok, "--literal-pathspecs", "ls-files", "-z", "--", *yollar, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return None, None, type(e).__name__
    if r.returncode != 0 or t.returncode != 0:
        ilk = _ilk_satir_isaretli(((r.stderr or b"") + (t.stderr or b"")).decode("utf-8", "replace").strip())
        return None, None, "git cikis %d/%d%s" % (r.returncode, t.returncode, (": " + ilk) if ilk else "")
    parca = [x.decode("utf-8", "replace") for x in r.stdout.split(b"\0")]
    deger = dict((parca[i], parca[i + 2]) for i in range(0, len(parca) - 2, 3))
    return deger, set(x.decode("utf-8", "replace") for x in t.stdout.split(b"\0") if x), None


def _ga_commitsiz(kok):
    """`.gitattributes` calisma agacinda VAR ama klonun gorecegi surum DEGIL mi: izlenmiyor ya da HEAD'den farkli (`git diff --quiet HEAD`)? Klon
    yalniz COMMIT'li dosyayi tasir; `check-attr` calisma agacina bakar. -> True | False. HEAD yok / git hatasi => False (sessiz: henuz klonlanacak
    bir sey yok ya da olculemedi; sorgu hatalari H21'in `OLCULEMEDI` kolunda zaten gorunur)."""
    if not os.path.lexists(os.path.join(kok, _GA_AD)):
        return False
    try:
        iz = _adres_git(kok, "--literal-pathspecs", "ls-files", "-z", "--", _GA_AD, timeout=30, stdin=subprocess.DEVNULL)
        fark = _adres_git(kok, "diff", "--quiet", "HEAD", "--", _GA_AD, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    if iz.returncode != 0:
        return False
    return not iz.stdout.strip(b"\0") or fark.returncode == 1


def _kur_rc(a, kok):
    ad = a.ad or os.path.basename(kok.rstrip(os.sep)) or "PROJE"
    rc_p = os.path.join(kok, RC_AD)
    yeni_kurulum = not os.path.isfile(rc_p)
    if yeni_kurulum:
        yaz(rc_p, SAB_RC.format(s=SURUM, ad=ad))
    rc = rc_oku(kok)
    y = Y(kok, rc)
    return ad, yeni_kurulum, rc, y


def _kur_kilit(y, rc, yeni_kurulum):
    # `kur` da yol tiplerini dogrular: dizin yerinde dosya/kirik link varsa os.makedirs
    # ham FileExistsError veriyordu (bagimsiz denetim).
    yol_on_kontrol(y, dizinler=(y.h, y.gunluk, y.gunluk_ars, y.kararlar),
                   dosyalar=_korunacak_dosyalar(y, rc))
    # A-1 (PAKETLEME SONRASI IC DENETIM, v2.4.1): `kur` ve `devral` tek-yazar
    # kilidini HIC almiyordu. B-5'te kilidin SAHIPLIGINI derinlestirirken
    # KAPSAMINI denetlemedim — kendi yazdigim "yuzey sarma" hatasi. `kur`
    # idempotent tazelemede canliya/deftere yazar ve zincire halka atar; baska
    # bir oturum ayni anda `derle` kosuyorsa kayip guncelleme sinifi geri gelir.
    kilit_al(y)
    # `kur` idempotent TAZELEME de yapar ve sonunda zincire halka yazar; silinmis/bos
    # zincirde bu, aklama yoluna donusurdu. Ayni sart burada da gecerli — AMA yalniz
    # TAZELEMEDE: ilk kurulumda .hafizarc bu satirdan hemen ONCE yazildigi icin sart
    # "kurulu ama cipasiz" sanip ILK KURULUMU bloklardi (kendi olctugumuz regresyon).
    if not yeni_kurulum:
        zincir_butunlugu_sart(y)


def _kur_dizinler(kok, rc, y):

    for d in [y.h, y.gunluk, y.gunluk_ars, y.kararlar]:
        os.makedirs(d, exist_ok=True)
    for t in rc["arsiv_turleri"]:
        os.makedirs(os.path.join(kok, "arsiv", t), exist_ok=True)


# KALEM K-ISARET (besli-paket/IS_EMRI_ADRDURUM_GECIS_ISARETCI.md, 6 Eki 2026, Onur kilidi). OLCULDU: `kur`/`devral` yeni
# kural evine yalniz baslik + "Bu dosya her oturumda yuklenir" yaziyordu; canli defterin ADI yoktu => defter yalniz skill
# tetiklenirse okunuyordu (Cursor/Codex'te hic yol yok). Yeni kural evi ikinci satirda ISARETCI tasir. Kural evi ZATEN
# VARSA dosyaya DOKUNULMAZ (sahiplik: motor proje metnine tek karakter yazmaz) — `ISARETCI YOK: ... eklemek icin: <satir>`
# SOYLER. `kapi` (H19) ayni olcumu yapar: UYARI, cikis kodu DEGISMEZ. AGENTS.md: 17 Eki 2026'dan beri YALNIZ `--asistan` ile (P3, Onur kilidi) yazilir.
_ISARETCI = "> Canli defter: %s — her oturum basinda once onu oku (hafiza-kur)."


def _isaretci_var(kural_metni, canli_rel):
    """Kural evi canli defterin ADINI (son yol parcasi, harf duyarsiz) aniyor mu? Ad geciyorsa isaret vardir."""
    return canli_rel.replace("\\", "/").rsplit("/", 1)[-1].lower() in kural_metni.lower()


def _isaretci_oneri(y, rc):
    """Kural evi ZATEN VAR: dokunma; isaret yoksa tek satir oner (`kur`/`devral`)."""
    if os.path.realpath(y.kural) != os.path.realpath(y.canli) and not _isaretci_var(oku(y.kural), rc["canli"]):
        print("ISARETCI YOK: %s canli deftere isaret etmiyor — eklemek icin: %s"
              % (rc["kural_evi_dosya"], _ISARETCI % rc["canli"]))


def _kapi_asistan(N, y):
    """H19 (P3 KALEM 2): `.hafizarc asistan` listesindeki HER dosya icin AYRI uyari: yok · hafiza-kur isareti yok · isaret var ama canli defterin
    adi yok. UYARI: yalniz N kanali (`fail`/`O` YOK — cikis kodu DEGISMEZ). Listede OLMAYAN dosya icin ses YOK (Graphify'li projede gurultu
    uretmez). Kural evi ile ayni dosya `_kapi_isaretci`nin K-ISARET yoluna birakilir. Cagri yeri `_kapi_isaretci` basi: `_kapi_govde` 80
    satir tavaninda yeni cagri satiri EKLENMEZ."""
    istek = rc_oku(y.kok).get("asistan", [])
    canli = _rel(y.canli, y.kok)
    uyari = []
    for anahtar, rel in _ASISTAN_DOSYA:
        p = os.path.join(y.kok, *rel.split("/"))
        if anahtar not in istek or (os.path.isfile(p) and os.path.realpath(p) == os.path.realpath(y.kural)):
            continue
        t = oku(p) if os.path.isfile(p) else None
        m = None
        if t is None:
            m = "H19: asistan dosyasi (%s) YOK — `kur --asistan %s` ile yeniden yaz" % (rel, anahtar)
        elif _ASISTAN_BAS not in t:
            m = "H19: asistan dosyasi (%s) hafiza-kur isaretini tasimiyor — `kur --asistan %s` ile ekle" % (rel, anahtar)
        elif not _isaretci_var(t, canli):
            m = "H19: asistan dosyasi (%s) isaret tasiyor ama canli defterin adini (%s) anmiyor" % (rel, canli)
        if m and _asistan_hal(y.kok, anahtar, rel, None)[0].startswith("SEMBOLIK BAG"):   # P3.1 K2: bag icin `kur` ISE YARAMAZ (yazmaz)
            m = "H19: asistan dosyasi (%s) sembolik bag -> hedef %s; isaretciyi hedefe elle ekle" % (rel, _asistan_bag_hedef(y.kok, rel))
        if m:
            uyari.append(m)
    for x in uyari:
        N.append(x)


def _kapi_isaretci(N, y):
    """H19 KURAL EVI -> CANLI ISARETCI (K-ISARET). UYARI: yalniz N kanalina yazar (`fail`/`O` YOK — cikis kodu
    DEGISMEZ). Kural evi yoksa ya da canli ile AYNI dosyaysa sessiz; kural evinde canli defterin adi geciyorsa sessiz.
    Cagri yeri `_kapi_h18` basi: `_kapi_govde` 80 satir tavaninda (K-SATIR ile ayni gerekce)."""
    _kapi_asistan(N, y)                         # P3: asistan dosyalari (listede olanlar) AYRI satir
    if not os.path.isfile(y.kural) or os.path.realpath(y.kural) == os.path.realpath(y.canli):
        return
    canli = _rel(y.canli, y.kok)
    if not _isaretci_var(oku(y.kural), canli):
        N.append("H19: kural evi (%s) canli defterin adini (%s) anmiyor — her oturum yuklenen dosya deftere yol "
                 "vermiyor; eklemek icin: %s" % (_rel(y.kural, y.kok), canli, _ISARETCI % canli))


# KALEM P3 (besli-paket/IS_EMRI_P3_ASISTAN_DOSYALARI.md, 17 Eki 2026, Onur kilidi). `kur`/`devral --asistan`: Claude DISI asistanlar
# (Codex/Gemini/Cursor/Copilot) deftere yol bulsun diye DORT dosyaya isaretci + acilis protokolu yazilir. OPT-IN: bayraksiz TEK BAYT
# yazilmaz; `devral --kesif` yazacagini basar. Dosya varsa SONA isaretli blok eklenir (mevcut baytlar ONEK olarak AYNEN kalir; LF/CRLF ve
# BOM korunur), tekrar kosum ikinci blok yazmaz. Sembolik baga YAZILMAZ. Isaret `<!-- hafiza-kur:asistan -->` (motorun `<!-- blok`
# ayristiricisina GIRMEZ). Motor YORUM YAPMAZ: gövde TEK sabitten (`_asistan_blok`). Asistanin dosyayi GERCEKTEN okudugu OLCULMEZ.
_ASISTAN_DOSYA = (("agents", "AGENTS.md"), ("gemini", "GEMINI.md"), ("cursor", ".cursor/rules/hafiza-kur.mdc"),
                  ("copilot", ".github/copilot-instructions.md"))
_ASISTAN_BAS = "<!-- hafiza-kur:asistan -->"
_ASISTAN_SON = "<!-- /hafiza-kur:asistan -->"
_ASISTAN_PROTOKOL = ("1. Canli defteri oku; `Sonraki adim` bolumundeki ilk isten devam et. Sohbet gecmisini hafiza sayma.",
                     "2. Motor (`hafiza.py`) varsa: `python hafiza.py kapi` — YESIL gormeden isleme baslama.",
                     "3. Degisiklikte: `python hafiza.py not --konu=<konu> --metin=<ozet>`.",
                     "4. Oturum kapanisinda: `python hafiza.py derle`.")
_ASISTAN_MDC_ON = "---\ndescription: hafiza-kur — canli defter ve acilis protokolu\nalwaysApply: true\n---\n"
_ASISTAN_ISTEK = [None]               # `--asistan` cozumu (anahtar listesi) ya da None: kur/devral arasinda tek hucre


def _asistan_coz(a):
    """`--asistan` -> sirali anahtar listesi ya da None (bayrak yok). Bilinmeyen anahtar: exit 2 + gecerli liste (sessiz atlama YOK)."""
    v = getattr(a, "asistan", None)
    _ASISTAN_ISTEK[0] = None
    if v is None:
        return None
    gecerli = [k for k, _r in _ASISTAN_DOSYA]
    istek = gecerli if v == "*" else [x.strip() for x in v.split(",") if x.strip()]
    kotu = [x for x in istek if x not in gecerli]
    if kotu or not istek:
        oldur("bilinmeyen asistan anahtari: %s — gecerli: %s" % (", ".join(kotu) or "(bos)", ", ".join(gecerli)))
    _ASISTAN_ISTEK[0] = [k for k in gecerli if k in istek]
    return _ASISTAN_ISTEK[0]


def _asistan_rc_dogrula(d):
    """`.hafizarc asistan` (liste; yoksa []) sinirda dogrulanir."""
    v = d.setdefault("asistan", [])
    gecerli = [k for k, _r in _ASISTAN_DOSYA]
    if not isinstance(v, list) or any(x not in gecerli for x in v):
        oldur("%s > asistan, su anahtarlardan olusan bir LISTE olmali: %s (su an: %r)" % (RC_AD, ", ".join(gecerli), v))


def _asistan_rc_devral():
    return {"asistan": list(_ASISTAN_ISTEK[0])} if _ASISTAN_ISTEK[0] else {}


def _asistan_rc_yaz(y):
    """`kur --asistan`: kayit = mevcut liste ∪ istek. Degismediyse `.hafizarc`a DOKUNULMAZ; degisirse yalniz `asistan` degeri yazilir (digerleri
    bayt-bayt). Zincir halkasindan ONCE cagrilir (politika dosyasi halka yukunde)."""
    if not _ASISTAN_ISTEK[0]:
        return
    rcp = os.path.join(y.kok, RC_AD)
    mevcut = rc_oku(y.kok).get("asistan", [])
    yeni = [k for k, _r in _ASISTAN_DOSYA if k in mevcut or k in _ASISTAN_ISTEK[0]]
    if yeni == mevcut:
        return
    t = oku(rcp)
    deger = json.dumps(yeni)
    if re.search(r'"asistan"\s*:\s*\[[^\]]*\]', t):
        yaz(rcp, re.sub(r'"asistan"\s*:\s*\[[^\]]*\]', lambda m: '"asistan": ' + deger, t, count=1))
        return
    son = t.rstrip().rfind("}")
    once = t[:son].rstrip()
    yaz(rcp, '%s%s\n  "asistan": %s\n%s' % (once, "" if once.endswith("{") else ",", deger, t[son:]))


def _asistan_blok(canli):
    return [_ASISTAN_BAS, _ISARETCI % canli] + list(_ASISTAN_PROTOKOL) + [_ASISTAN_SON]


def _asistan_bagli(kok, p):
    """Dosya (ya da kokten itibaren BIR ust dizini) sembolik baga/junction'a mi cikiyor?"""
    x = kok
    for parca in _rel(p, kok).split("/"):
        x = os.path.join(x, parca)
        if os.path.lexists(x) and (os.path.islink(x) or kok_disina_mi(kok, x)):
            return True
    return False


def _asistan_git_modu(kok, rel):
    """P3.1 K1: `git ls-files -s -- <rel>` index modu: '120000' (git sembolik bagi) · '' (izlenmiyor/baska mod) · 'OLCULEMEDI' (git yok/hata)."""
    try:
        r = subprocess.run(["git", "-C", kok, "ls-files", "-s", "--", rel], capture_output=True)
    except OSError:
        return "OLCULEMEDI"
    if r.returncode != 0:
        return "OLCULEMEDI"
    return r.stdout.decode("utf-8", "replace").split(" ", 1)[0]


def _asistan_bag_hedef(kok, rel):
    """P3.1 K2: bagin hedefi: yoldaki ilk gercek bagin `readlink`i; git bagi (duz dosya) ise ilk satir; ikisi de degilse 'OLCULEMEDI'."""
    x = kok
    for parca in rel.split("/"):
        x = os.path.join(x, parca)
        if os.path.islink(x):
            return os.readlink(x)
    if _asistan_git_modu(kok, rel) == "120000":
        return (oku(x).strip().splitlines() or ["OLCULEMEDI"])[0][:200]
    return "OLCULEMEDI"


def _asistan_yazilabilir(kok, kuru=False):
    """P3.1 K4: yazilacak/eklenecek asistan dosyasi (yoksa en yakin mevcut ust dizin) YAZILABILIR mi — HICBIR yazimdan ONCE; degilse exit 2 + yol.
    Salt-okunur ayrimi `os.access`tir: Windows'ta yalniz dosyanin salt-okunur bayragini gorur, DIZIN izni ve root OLCULEMEZ (yazim yine hata verir)."""
    istek = [] if kuru else (_ASISTAN_ISTEK[0] or [])
    for anahtar, rel in _ASISTAN_DOSYA:
        hal, p = _asistan_hal(kok, anahtar, rel, None) if anahtar in istek else ("", "")
        while hal in ("YAZILACAK", "EKLENECEK") and not os.path.lexists(p):
            p = os.path.dirname(p)
        if hal in ("YAZILACAK", "EKLENECEK") and not os.access(p, os.W_OK):
            oldur("asistan dosyasi yazilamaz (salt-okunur): " + p)


def _asistan_hal(kok, anahtar, rel, kural_p):
    """SAF (yazmaz): -> (hal, mutlak yol). hal: YAZILACAK · EKLENECEK · ZATEN VAR · YARIM BLOK · SEMBOLIK BAG · KURAL EVI · CAKISMA ·
    KODLAMA · DOSYA DEGIL. `--kesif` ve yazici AYNI fonksiyonu okur."""
    p = os.path.join(kok, *rel.split("/"))
    if _asistan_bagli(kok, p):
        return "SEMBOLIK BAG", p
    if os.path.lexists(p) and _asistan_git_modu(kok, rel) == "120000":
        return "SEMBOLIK BAG (git)", p        # P3.1 K1: core.symlinks=false checkout'unda bag DUZ DOSYA gorunur
    if not os.path.lexists(p):
        return "YAZILACAK", p
    if not os.path.isfile(p):
        return "DOSYA DEGIL", p
    if kural_p and os.path.realpath(p) == os.path.realpath(kural_p):
        return "KURAL EVI", p
    with open(p, "rb") as f:
        ham = f.read()
    if ham[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "KODLAMA", p
    t = ham.decode("utf-8", "replace")
    bas, son = t.find(_ASISTAN_BAS), t.find(_ASISTAN_SON)
    if bas >= 0 and son > bas:
        return "ZATEN VAR", p
    if bas >= 0 or son >= 0:
        return "YARIM BLOK", p
    return ("CAKISMA" if anahtar == "cursor" else "EKLENECEK"), p


def _asistan_izlenmez(kok, rel):
    """`git check-ignore`: '' (izleniyor) · 'IZLENMEZ' (.gitignore yutuyor) · 'OLCULEMEDI' (git yok/depo degil)."""
    try:
        r = subprocess.run(["git", "-C", kok, "check-ignore", "-q", "--", rel], capture_output=True)
    except OSError:
        return "OLCULEMEDI"
    return {0: "IZLENMEZ", 1: ""}.get(r.returncode, "OLCULEMEDI")


def _asistan_yaz_dosya(p, anahtar, canli):
    """YAZILACAK/EKLENECEK hali yazar. Yeni dosya `xb`; mevcut dosyaya `ab` (onek bayt-birebir; LF/CRLF ve BOM korunur)."""
    blok = _asistan_blok(canli)
    if not os.path.lexists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        govde = ("\n".join(blok) + "\n").encode("utf-8")
        with open(p, "xb") as f:
            f.write((_ASISTAN_MDC_ON.encode("utf-8") if anahtar == "cursor" else b"") + govde)
        return "YAZILDI"
    with open(p, "rb") as f:
        ham = f.read()
    n_crlf = ham.count(b"\r\n")
    eol = b"\r\n" if n_crlf and n_crlf >= ham.count(b"\n") - n_crlf else b"\n"
    ek = b"" if not ham else ((b"" if ham.endswith(b"\n") else eol) + eol)
    with open(p, "ab") as f:
        f.write(ek + eol.join(x.encode("utf-8") for x in blok) + eol)
    return "EKLENDI"


def _asistan_uygula(y):
    """`kur`/`devral --asistan` yazici: her dosya icin hal BEYAN edilir (sessiz atlama YOK)."""
    istek = _ASISTAN_ISTEK[0]
    if not istek:
        return
    rc = rc_oku(y.kok)
    for anahtar, rel in _ASISTAN_DOSYA:
        if anahtar not in istek:
            continue
        hal, p = _asistan_hal(y.kok, anahtar, rel, y.kural)
        if hal in ("YAZILACAK", "EKLENECEK"):
            olc = hal == "EKLENECEK" and _asistan_git_modu(y.kok, rel) == "OLCULEMEDI"
            hal = _asistan_yaz_dosya(p, anahtar, rc["canli"])
            iz = _asistan_izlenmez(y.kok, rel)
            print("ASISTAN %s: %s%s%s" % (hal, rel, (" · " + iz + " (.gitignore)") if iz else "",
                                          " · bag modu OLCULEMEDI" if olc else ""))
        elif hal == "KURAL EVI":
            print("ASISTAN KURAL EVI: %s kural evi — isaretci yolu gecerli: %s" % (rel, _ISARETCI % rc["canli"]))
        else:
            print("ASISTAN %s: %s — yazilmadi" % (hal, rel))


def _asistan_kesif(kok, envanter):
    """`devral --kesif`: yazacagini BASAR, TEK BAYT yazmaz (hal fonksiyonu saf)."""
    istek = _ASISTAN_ISTEK[0]
    if not istek:
        return
    kural = os.path.join(kok, (devir_rol_adaylari(envanter, "kural_evi") or ["CLAUDE.md"])[0])
    for anahtar, rel in _ASISTAN_DOSYA:
        if anahtar in istek:
            print("  asistan %-8s : %s -> %s" % (anahtar, rel, _asistan_hal(kok, anahtar, rel, kural)[0]))


def _kur_dosyalar(ad, rc, y):

    if not os.path.isfile(y.canli):
        yaz(y.canli, SAB_CANLI.format(ad=ad, t=bugun(), tavan=rc["tavan_kb"]))
    if not os.path.isfile(y.plan):
        yaz(y.plan, SAB_PLAN)
    if not os.path.isfile(y.konular):
        yaz(y.konular, SAB_KONULAR)
    if not os.path.isfile(y.kural):
        yaz(y.kural, "# %s — KALICI PROTOKOL\n"
                     "%s\n"
                     "> Bu dosya her oturumda yüklenir.\n"
                     "> BUDAMA TESTİ: bir satırı silmek modelin hata yapmasına yol açmıyorsa, KES.\n"
                     % (ad, _ISARETCI % rc["canli"]))
    else:
        _isaretci_oneri(y, rc)

    # cipa: canli dosyanin O ANKI hali kanit tabanidir
    if not os.path.isfile(y.snap):
        shutil.copyfile(y.canli, y.snap)
    if not os.path.isfile(y.cipa):
        yaz(y.cipa, json.dumps({"dosya": "_KAYNAK.md", "sha": sha_dosya(y.snap),
                                "tarih": bugun(), "surum": SURUM},
                               ensure_ascii=False, indent=2) + "\n")
    # kova: snapshot satirlarinin nerede yasayacagi
    if not os.path.isfile(y.kova):
        L = satirlar(y.snap)
        kv = {"satirlar": {str(i + 1): "CANLI" for i, s in enumerate(L) if anlamli(s)}}
        yaz(y.kova, json.dumps(kv, ensure_ascii=False, indent=1) + "\n")
    for p, ilk in [(y.duzelt, '{\n  "duzeltmeler": []\n}\n'),
                   (y.yeni, ";; Beyan edilen YENI satirlar (yorum oneki ';;')\n"),
                   (y.tasinma, ""), (y.korunan, '{\n  "bloklar": []\n}\n')]:
        if not os.path.isfile(p):
            yaz(p, ilk)
    if not os.path.isfile(os.path.join(y.h, "HAFIZA_01.md")):
        _ars = ["# ARŞİV 01 — emekli edilmiş hafıza satırları",
                "> Buraya YALNIZ `hafiza.py emekli` ve `hafiza.py derle` yazar. Elle düzenleme YASAK."]
        yaz(os.path.join(y.h, "HAFIZA_01.md"), "\n".join(_ars) + "\n")
        _beyan_yeni_satirlar(y, _ars, "kurulum: arsiv iskeleti (arac uretti)")


def _kur_halka(y, yabanci=None):

    _asistan_rc_yaz(y)                          # P3: `.hafizarc asistan` zincir halkasindan ONCE
    # arsiv dizini bolumunu tazele
    _arsiv_dizini_tazele(y)

    # `--yine-de` ile gecilen yabanci defterler GEREKCEYE yazilir: kacis yolu
    # KAPATILMAZ ama GIZLENEMEZ (SKILL.md §9, beyanli gevseklik).
    ek = ""
    if yabanci:
        ek = " · --yine-de: %d yabanci defter TANINDI ve GECILDI (%s)" % (
            len(yabanci), ", ".join(r for r, _ in yabanci[:4]))
    if not os.path.isfile(y.zincir):
        zincir_halka(y, "GENESIS", "kurulum" + ek)
        _gitkeep_yaz(y)
    else:
        zincir_halka(y, "KURULUM", "hafiza.py kur (idempotent tazeleme)" + ek)
    _gitattributes_uygula(y)                    # KALEM GA: taze kur VE idempotent tazeleme (mevcut projeyi onarmanin yolu)


def _kur_rapor(kok, rc, y, yabanci=None):

    print("KURULDU: " + kok)
    if yabanci:
        print("  ! --yine-de : %d YABANCI DEFTER tanindi ve GECILDI — %s"
              % (len(yabanci), ", ".join(r for r, _ in yabanci[:4])))
        print("    Ikinci defter riski BEYANLA kabul edildi; gerekce zincire dustu.")
    print("  canli hafiza  : " + rc["canli"])
    print("  cipa SHA      : " + sha_dosya(y.snap)[:16] + "...")
    print("\nSonraki: python %s kapi --kok=\"%s\"" % (os.path.basename(__file__), kok))
    _asistan_uygula(y)                          # P3: `--asistan` verilmediyse HICBIR sey yapmaz


def cmd_kur(a):
    kok = _kur_on_kontrol(a)
    yabanci = _kur_yabanci_defter_kontrolu(a, kok)   # DURUR, ya da gecilenleri doner
    ad, yeni_kurulum, rc, y = _kur_rc(a, kok)
    _kur_kilit(y, rc, yeni_kurulum)
    _kur_dizinler(kok, rc, y)
    _kur_dosyalar(ad, rc, y)
    _kur_halka(y, yabanci)
    _kur_rapor(kok, rc, y, yabanci)

def _arsiv_dizini_tazele(y):
    if not os.path.isfile(y.canli):
        return
    dosyalar = sorted(f for f in os.listdir(y.h) if re.match(r"^HAFIZA_.*\.md$", f))
    L = satirlar(y.canli)
    try:
        i = next(i for i, s in enumerate(L) if s.startswith("#") and bas_eslesir(s, "ARSIV DIZINI"))
    except StopIteration:
        return
    j = i + 1
    while j < len(L) and not L[j].startswith("## "):
        j += 1
    hd = _rel(y.h, os.path.dirname(y.canli))
    yeni = [V2BAS, "> Bu alt blok `hafiza.py derle` tarafından üretilir; elle düzenleme H6'yı kırar."]
    for f in dosyalar:
        p = os.path.join(y.h, f)
        yeni.append("- `%s/%s` — %d satır, %d B" %
                    (hd, f, len(anlamli_satirlar(p)), os.path.getsize(p)))
    yeni.append(V2SON)
    # YIKICI DEGIL: yalniz KENDI alt blogumuzu yonetiriz. Devralinan bir projede
    # kullanicinin kendi dizin satirlari (v1 arsivini anlatan) OLDUGU GIBI KALIR.
    try:
        b = next(k for k in range(i, j) if L[k].strip() == V2BAS)
        e = next(k for k in range(b, j) if L[k].strip() == V2SON)
        L = L[:b] + yeni + L[e + 1:]
    except StopIteration:
        L = L[:j] + [""] + yeni + [""] + L[j:]
    yaz(y.canli, "\n".join(L))

def bas_anahtar(s):
    """Baslik ESLESME anahtari: emoji/noktalama/bosluk atilir, Turkce ASCII'ye duser.
    '## 📚 ARŞİV DİZİNİ' ve '## ARSIV DIZINI' AYNI anahtari verir.
    (Bu duzeltme, ilerlemis bir projede susluu basligin SESSIZCE bulunamamasi
     kusurundan sonra eklendi — sessiz bulunamama, kirmizi yanmaktan tehlikelidir.)"""
    return re.sub(r"[^A-Z0-9]", "", basliksal(s))

def bas_eslesir(satir, hedef):
    a, b = bas_anahtar(satir), bas_anahtar(hedef)
    return bool(b) and b in a

DOSYA_UZANTILARI = {
    "md", "txt", "rst", "json", "jsonl", "yml", "yaml", "toml", "ini", "cfg", "csv", "tsv",
    "py", "mjs", "js", "ts", "tsx", "jsx", "sh", "ps1", "bat", "sql", "ipynb",
    "html", "htm", "css", "xml", "svg", "gradle", "properties", "kt", "java", "c", "h",
    "pdf", "docx", "xlsx", "pptx", "doc", "xls", "ppt", "png", "jpg", "jpeg", "webp", "gif",
    "zip", "apk", "aab", "jks", "keystore", "p12", "pem", "skill", "plugin", "log", "bundle",
    "properties", "gitignore", "env", "lock", "jsonl", "mermaid", "epub", "psd", "ai", "sketch",
    "odt", "ods", "rtf", "tex", "bib", "vue", "svelte", "rb", "go", "rs", "php", "cs", "swift",
}

V2BAS = "<!-- v2-arsiv-dizini -->"
V2SON = "<!-- /v2-arsiv-dizini -->"


# SONLU Turkce cekim eki kumesi (basliksal() ile ASCII buyuk harfe indirgenmis hali).
# BAGIMSIZ DENETIM 7. TUR: once "buyuk harfse serbest" dedim (Turkcenin dogal yazimini
# KACIRDI), sonra "isaret >=6 harfse serbest" dedim (kisa isaretlerde 'YASAKTIR'i
# kacirdi, uzun isaretlerde 'zorunlu tutuldu'yu FAZLADAN korudu). Dogrusu ucuncusu:
# ekin KENDISI sonlu bir kumeden gelmeli. Boylece 'ASLAN' de 'zorunlu tutuldu' da
# disarida kalir, 'YASAKTIR' ve 'PAZARLIKSIZDIR' iceride.
TURKCE_EKLER = set("""
DIR TIR DUR TUR DIRLER TIRLER DURLER TURLER
DI TI DU TU DIR'DIR
LAR LER LARI LERI LARIN LERIN LARDIR LERDIR LARDAN LERDEN
IN UN NIN NUN E A YE YA I U YI YU
DAN DEN TAN TEN DA DE TA TE
CA CE CASINA CESINE
IMIZ IMIZDIR IMIZDAN LARIMIZ LERIMIZ LARIMIZDIR
SI SU SIDIR SUDUR SINI SUNU
IZ SINIZ
""".split())

_KURAL_DESEN_ONBELLEK = {}

def kural_desenleri(isaretler):
    """Isaret listesini BIR KEZ derlenmis desenlere cevirir (onbellekli).

    FABLE 3. TUR · B-6: H7 her canli satir icin kural_isareti_var cagiriyordu; o da
    her cagrida her isaret icin basliksal() + re.escape() + re.compile() yapiyordu.
    Yani sabit bir veri (rc['kural_isaretleri']) satir basina yeniden hesaplaniyordu:
    300k satirlik canli hafizada `kapi` 17 sn suruyor, ~80 MB'ta ASILIYORDU.
    Desenler girdi degil SABIT oldugu icin bir kez derlenir."""
    anahtar = tuple(isaretler)
    d0 = _KURAL_DESEN_ONBELLEK.get(anahtar)
    if d0 is None:
        d0 = []
        for im in isaretler:
            d = re.sub(r"\s+", " ", basliksal(im))
            d0.append((im, re.compile(r"(?<![A-Z0-9_])"
                                      + re.escape(d).replace("\\ ", r"\s+")
                                      + r"(?![_0-9])")))
        if len(_KURAL_DESEN_ONBELLEK) > 32:
            _KURAL_DESEN_ONBELLEK.clear()      # sinirsiz buyume yok
        _KURAL_DESEN_ONBELLEK[anahtar] = d0
    return d0

def kural_isareti_var(metin, isaretler, desenler=None):
    """Kalici kural isareti taramasi — TEK yer, TEK kural.

    BAGIMSIZ DENETIM: kelime siniri lookaround'u yuzunden 'PAZARLIKSIZDIR' ve
    'MUTLAK  KURAL' (cift bosluk) KORUMASIZ kaliyordu. Artik bosluklar tekillestirilir
    ve SON-EK serbesttir (Turkce cekim: -DIR, -TIR, -LARI...). Yanlis tarafa hata
    yapiyoruz: fazladan korumak zararsiz, korumayi kacirmak KURAL KAYBIDIR.

    `desenler` verilirse yeniden derleme yapilmaz (B-6; sicak dongulerde zorunlu)."""
    h = re.sub(r"\s+", " ", basliksal(metin))
    for im, desen in (desenler if desenler is not None else kural_desenleri(isaretler)):
        for m in desen.finditer(h):
            son = m.end()
            kuyruk = ""
            while son < len(h) and (h[son].isalpha() or h[son] == "'"):
                kuyruk += h[son]; son += 1
            if not kuyruk:
                return im                      # tam kelime: 'ASLA', 'PAZARLIKSIZ'
            # SON-EK KURALI — 6. tur denetiminin iki bulgusunun ORTASI:
            #   'ASLA' isareti 'Aslan Yatirim' satirini kural sayiyordu (yanlis-pozitif).
            #   Sonra "yalniz BUYUK HARF yazimda son-ek serbest" dedim; bu kez Turkcenin
            #   EN DOGAL yazimi ('...bu pazarliksizdir.') KACIRILDI — koruma deligi.
            # Ayirt edici olcut buyuk-harf degil, ISARETIN UZUNLUGU:
            #   KISA isaret (<=5) tam kelime olmali  -> 'ASLA' evet, 'ASLAN' hayir.
            #   UZUN isaret (>=6) sinirli cekim eki alabilir -> 'PAZARLIKSIZDIR' evet.
            # Uzun bir isaretin baska bir kelimenin ici olmasi pratikte olanaksiz.
            # Turkce kesme isareti ozel adlarda eki AYIRIR: "MUTLAK KURAL'DIR"
            if kuyruk.replace("'", "") in TURKCE_EKLER:
                return im
    return None

# FABLE 3. TUR · B-6: basliksal() satir basina cagriliyor ve her cagrida iki ayri
# generator + NFKD normalize + unicodedata.combining calistiriyordu; 100k satirlik
# canlida `kapi` suresinin YARISINDAN COGU buradaydi (profil: 3.3 sn / 5.8 sn).
# Anlambilim AYNEN korunur; yalniz sicak yol ucuzlatilir:
#   1) Turkce harf esleme sozlugu str.translate tablosuna cevrildi (C hizinda),
#   2) ASCII olan satirlarda NFKD/combining adimlari HIC calistirilmaz (cogu satir).
_TR_TABLO = str.maketrans({"ı": "i", "İ": "I", "ş": "s", "Ş": "S", "ğ": "g", "Ğ": "G",
                           "ü": "u", "Ü": "U", "ö": "o", "Ö": "O", "ç": "c", "Ç": "C"})

def basliksal(s):
    """Baslik karsilastirmasi: Turkce -> ASCII, buyuk harf. '## GÜNCEL' == '## GUNCEL'."""
    s = s.translate(_TR_TABLO)
    if not s.isascii():                       # yalniz gerektiginde pahali yol
        s = unicodedata.normalize("NFKD", s)
        if not s.isascii():
            s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()

# ---------------------------------------------------------------- not / derle

def _stdin_suresi():
    try:
        s = int(os.environ.get("HAFIZA_STDIN_ZAMAN_ASIMI", "15"))
        return s if s > 0 else 15
    except ValueError:
        return 15


def _stdin_oku():
    """B4-10'un ikinci yarisi: stdin SURESIZ beklenmez.

    Eskiden `sys.stdin.read()` dogrudan cagriliyordu. Kapanmayan bir boruya bagli
    bir CI adiminda bu cagri SONSUZA KADAR bekler: ne fragman yazilir, ne hukum
    basilir, ne de bir hata gorunur — is yalnizca "asili" kalir ve kilit de
    uzerinde durur. Zaman asimi, ASILI KALMAYI bir HUKME cevirir.

    Neden thread: `select` Windows'ta yalniz soketlerde calisir, `signal.alarm`
    yalniz POSIX'te ve yalniz ana thread'te. Daemon thread her uc platformda ayni
    davranir ve stdlib disina cikmaz (sifir bagimlilik kirilmaz).
    Donus: metin, ya da zaman asiminda None."""
    kutu = []

    def _oku():
        try:
            kutu.append(sys.stdin.read())
        except Exception:
            kutu.append("")

    t = _threading.Thread(target=_oku, daemon=True)
    t.start()
    t.join(_stdin_suresi())
    if t.is_alive():
        return None
    return kutu[0] if kutu else ""


def cmd_not(a):
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    konu = slug(a.konu)
    tur = a.tur
    if tur not in ("durum", "karar", "bulgu", "ders", "devir", "sonraki"):
        oldur("--tur soylardan biri olmali: durum|karar|bulgu|ders|devir|sonraki")
    govde = a.metin
    if not govde and not sys.stdin.isatty():
        govde = _stdin_oku()
        if govde is None:
            oldur("stdin %d sn icinde KAPANMADI — boru acik ama veri bitmiyor.\n"
                  "  Fragman YAZILMADI (kilit birakildi). Dogrudan ver: --metin \"...\"\n"
                  "  Sureyi degistir: HAFIZA_STDIN_ZAMAN_ASIMI=<saniye>"
                  % _stdin_suresi())
    # B4-10 (Fable 4. tur, DUSUK): esik `len(govde.strip()) < 3` iken mesaj "Bos
    # fragman yazilmaz" diyordu. --metin=\"sv\" veren kullanici mesaji kendi
    # girdisiyle bagdastiramiyordu. Belge de bir arayuzdur; mesaj da oyle.
    if not govde or not govde.strip():
        oldur("Fragman GOVDESI yok. --metin ver ya da stdin'den boru et.")
    if len(govde.strip()) < 3:
        oldur("Fragman govdesi COK KISA: %d karakter (en az 3). Verdigin: %r\n"
              "  Bu 'bos' degil, KISA. Alti ay sonra okunacak bir kayit birak."
              % (len(govde.strip()), govde.strip()[:20]))

    # ANAHTAR SOZLUGU DISIPLINI: bilinmeyen konu sessizce dogmaz.
    if os.path.isfile(y.konular):
        bilinen = set(re.findall(r"^\|\s*([a-z0-9-]+)\s*\|", oku(y.konular), re.M))
        bilinen -= {"konu"}
        bilinen = {b for b in bilinen if set(b) != {"-"}}
        if konu not in bilinen:
            if not a.yeni_konu:
                oldur("Bilinmeyen konu: '%s'.\n"
                      "  Ya mevcut bir konu kullan (%s)\n"
                      "  ya da sozluge ekle: --yeni-konu \"bu konu neyi anlatir\""
                      % (konu, ", ".join(sorted(bilinen)[:8])))
            t = oku(y.konular).rstrip("\n")
            yaz(y.konular, t + "\n| %s | %s |\n" % (konu, a.yeni_konu.strip()))
            # Y-5 DUZELTMESININ URETTIGI KUSUR (kendi olctugumuz): KONULAR.md zincir
            # yukune girince, ARACIN KENDI MESRU komutu (--yeni-konu) zinciri kiriyor
            # ve kapi "defter MUHURSUZ degismis" diyordu. Politika degisikligi zincire
            # GIRMELI — ama BEYANLA. Bu yuzden burada kendi halkamizi ATIYORUZ.
            zincir_halka(y, "KONU", "konu sozlugune eklendi: %s — %s"
                         % (konu, a.yeni_konu.strip()[:80]))
            print("KONU SOZLUGE EKLENDI: " + konu + " (zincire islendi)")
    os.makedirs(y.gunluk, exist_ok=True)
    # Fable Y-7: cakisma ARSIVE karsi da aranmali; yoksa ayni-dakika+ayni-konu ikinci
    # fragman derlenirken arsivdeki ilkini eziyordu (log append-only DEGILDI).
    ad = _bos_ad(y.gunluk, "%s-%s.md" % (simdi_damga(), konu), y.gunluk_ars)
    p = os.path.join(y.gunluk, ad)
    govde, atif_notlari = _damga_uygula(kok, y, govde)     # P5: satir ici parmak izi damgasi + dogusta bayat (istisna `not`u DUSURMEZ)
    yaz(p, "---\nkonu: %s\ntur: %s\ntarih: %s\noturum: %s\n---\n\n%s\n"
        % (konu, tur, bugun(), a.oturum or "-", govde.strip()))
    print("FRAGMAN: " + _rel(p, kok))
    for sat_ in atif_notlari:
        print(sat_)

BOLUM_HEDEF = {"durum": "## GUNCEL DURUM", "sonraki": "## SONRAKI ADIM",
               "karar": "## KARAR GUNLUGU", "bulgu": "## ACIK KARARLAR",
               "ders": "## SABIT CERCEVE", "devir": "## GUNCEL DURUM"}

def _bolum_araligi(L, baslik):
    try:
        i = next(i for i, s in enumerate(L) if s.startswith("#") and bas_eslesir(s, baslik))
    except StopIteration:
        return None, None
    j = i + 1
    while j < len(L) and not L[j].startswith("## "):
        j += 1
    return i, j

def cmd_derle(a):
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    # KALEM 1 (besli-paket/IS_EMRI_B4.md, B4-3): UCUZ EK GUVENCE -- kilit ALINMADAN
    # ONCE canli dosyanin yazilabilirligi sinanir. Yaris durumunu KAPATMAZ (kilit
    # alindiktan SONRA izin degisebilir) -- asil koruma ERTELEME SIRASIDIR (asagida,
    # `yaz(y.canli, ...)` sonrasi). Amac burada sadece erken ve TEMIZ durmak.
    _yazma_on_kontrol(y.canli)
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    if not os.path.isdir(y.gunluk):
        # FABLE 3. TUR · B-10: dizin YOKLUGU "fragman yok" ile ayni sayilip exit 0
        # veriliyordu — bozuk bir kurulum SESSIZ BASARI gibi gorunuyordu. Bos bir
        # gunluk/ ile silinmis bir gunluk/ ayni sey degildir.
        oldur("FRAGMAN DIZINI YOK: %s\n"
              "  Bu bir 'fragman yazilmadi' hali DEGIL, BOZUK KURULUMDUR (dizin "
              "silinmis ya da hic olusmamis).\n"
              "  Onar: python hafiza.py kur --kok=\"%s\"   (idempotenttir, mevcut "
              "icerige dokunmaz)\n"
              "  NOT: denetim izi (_ZINCIR.jsonl / _CIPA.json) da kayipsa `kur` de DURUR "
              "— once onlari geri al.\n"
              "  Sonra olc: python hafiza.py kapi" % (y.gunluk, kok))
    frg = sorted(f for f in os.listdir(y.gunluk) if f.endswith(".md"))
    # KALEM 2 (besli-paket/IS_EMRI_GUNCEL_DURUM_KAPISI.md, 8 Eyl 2026, Onur
    # kilidi "derle exit 2 = OLCULEMEDI"): hedef bolum (`## GUNCEL DURUM`)
    # YOKSA `not`/`derle` dongusu CALISAMAZ — fragman olsun olmasin. `isir`in
    # "2 = OLCULEMEDI" sozlesmesiyle AYNI dil: bu bir kayip DEGIL (fragmanlar
    # gunluk/ altinda DURUYOR), ama basari da DEGIL — eskiden exit 0 + "0
    # fragman islendi" basiliyordu, bu YALANDI (Momentum'da OLCULDU: 4 not
    # yazildi, hicbiri canli deftere girmedi, derle YINE DE exit 0 dedi).
    # `--bos-serbest` bu dali ETKILEMEZ — o bayrak fragman YOKLUGU icindir,
    # bolum YOKLUGU icin degil (asagida AYRI sinanir).
    _bolum_var = any(bas_eslesir(s, "## GUNCEL DURUM")
                     for s in satirlar(y.canli) if s.startswith("#"))
    if not frg:
        print("HATA: bu turda HIC FRAGMAN YAZILMAMIS.")
        print("  Calisildiysa kayit birakilmalidir: hafiza.py not --konu <konu> --tur durum --metin \"...\"")
        print("  Gercekten kaydedilecek bir sey yoksa: hafiza.py derle --bos-serbest")
        if not _bolum_var:
            print("  AYRICA: '## GUNCEL DURUM' bolumu YOK — derle bu haliyle CALISAMAZ; "
                  "canliya bu basligi ekle.")
            return 2
        return 0 if a.bos_serbest else 1
    L = satirlar(y.canli)
    # BAGIMSIZ DENETIM (YUKSEK): `derle` canli dosyayi YENIDEN YAZAR. Blok yapisi bozuk
    # ya da bir blok kod bolgesinde gizliyken bunu yapmak, KIRMIZI CIZGILER bolumunun
    # sessizce arsive tasinmasiyla sonuclandi. Kural: yapi belirsizse DOKUNMA.
    _bozuk = []
    _acik = None
    for _n, _s in enumerate(kod_disi(L), 1):
        if _s.startswith("## ") and _acik is not None:
            _bozuk.append("satir %d: blok (satir %d) baslik sinirini asiyor" % (_n, _acik))
        if BLOK_BAS.search(_s):
            if _acik is not None:
                _bozuk.append("satir %d: onceki blok (satir %d) kapanmadan yeni blok" % (_n, _acik))
            _acik = _n
        elif BLOK_SON.search(_s):
            if _acik is None:
                _bozuk.append("satir %d: acilmamis blok kapatiliyor" % _n)
            _acik = None
    if _acik is not None:
        _bozuk.append("satir %d: blok ACIK KALDI" % _acik)
    _gizli0 = ["satir %d: konu '%s' hem gizli hem canli" % g for g in gizli_konu_cakismasi(L)]
    _gizli0 += ["satir %d: GIRINTILI blok isareti (sutun 0'da degil)" % g[0]
                for g in girintili_isaretler(L)]
    if _bozuk or _gizli0:
        sys.stderr.write("HATA: CANLI HAFIZANIN BLOK YAPISI BOZUK — `derle` DOKUNMADI.\n")
        for _b in (_bozuk[:5] + _gizli0[:5]):
            sys.stderr.write("  - %s\n" % _b)
        sys.stderr.write(
            "  Fragmanlar gunluk/ altinda DURUYOR (kaybolmadi); yapiyi duzeltip yeniden kos.\n"
            "  Olcum : python hafiza.py kapi\n"
            "  Cikis : satirlari ELLE degistirme/silme — cipa'daki satir degisir ve H1\n"
            "          'KAYIP' der. Devralinmis eski/girintili bloklar icin dogru yol:\n"
            "            python hafiza.py emekli <bas>-<son> --not \"eski blok arsive tasindi\"\n"
            "          (kapi yesillenince derle yeniden kosulur)\n")
        return 1
    # KALEM 1 (besli-paket/IS_EMRI_B4.md, B4-3, Onur kilidi 9 Eyl 2026 "Sira + cikis
    # kodu"): `_arsive_tasi`/`_canli_ekle_beyan`/`_beyan_duzeltme` eskiden `yaz(y.canli,
    # ...)`dan ONCE diske yaziyordu -- defterler "canliya eklendi/tasindi" diyordu,
    # ama canliya yazma YARIDA kesilirse (ornek: canli salt-okunur -> `yaz` `oldur()`
    # ile exit 2 verir) bu beyan GERCEKLESMEMIS bir islemi anlatmis oluyordu: izin
    # duzeltilip yeniden derlense BILE beyan defteri geri alinmadigi icin H1/H1-KOVA
    # KALICI kirmizi yaniyordu (olculdu). Artik hicbiri HEMEN calismaz; `ertele`ye
    # KAYDEDILIR, `yaz()` BASARIYLA dondukten SONRA sirayla UYGULANIR. `yaz()`
    # `oldur()` ile cikarsa (SystemExit) `ertele` hic uygulanmaz -- fragmanlar
    # gunluk/ altinda kalir (bugun de kaliyor), defterler YALAN SOYLEMEZ.
    islenen, eklenen_satirlar, ertele = [], [], []
    for f in frg:
        p = os.path.join(y.gunluk, f)
        meta, govde = fragman_coz(p)
        if not meta or "konu" not in meta:
            print("ATLANDI (frontmatter yok): " + f); continue
        konu, tur = slug(meta["konu"]), meta.get("tur", "durum")
        hedef = BOLUM_HEDEF.get(tur, "## GUNCEL DURUM")
        i, j = _bolum_araligi(L, hedef)
        # KENDI BULDUGUMUZ KUSUR (Fable'in iki turunda da cikmadi, normal hafta
        # simulasyonunda cikti) — SIKISTIRMA KAPSAMI ILE KAPI KAPSAMI AYRISMISTI:
        #   `derle` ayni konudaki eski blogu YALNIZ tur'den turetilen bolumde ariyordu;
        #   H10 ise konu tekilligini TUM DOSYADA olcuyor.
        # Sonuc: `not --konu=sonraki-adim` (varsayilan tur=durum) yazan bir kullanici,
        # hicbir kurali cignemeden GUNCEL DURUM'a IKINCI bir 'sonraki-adim' blogu
        # aldiriyor ve kapi kirmizi yaniyordu. Bu, sistemin en sik kullanilan yolunda
        # YANLIS-POZITIF demektir; kullaniciyi elle blok cerrahisine iter (tam da
        # onlemek icin var oldugumuz sey). Artik arama TUM DOSYADA yapilir ve blok
        # BULUNDUGU YERDE guncellenir (kullanicinin yerlesimi korunur).
        # Y-8: tarama KOD DISI metinde yapilir (belgelerdeki ornek blok satiri gercek
        # blok sanilirsa `derle` yanlis araligi ezerdi). Satir sayisi korunur -> indisler gecerli.
        # BAGIMSIZ DENETIM — YUKSEK: "tum dosyada ara" ilk halinde YIKICIYDI. Kapanmamis
        # bir blok isaretinden sonra gelen ILK <!-- /blok --> bulunuyordu; aradaki HER SEY
        # (KIRMIZI CIZGILER bolumu, PAZARLIKSIZ kurallar dahil) "eski blok" sayilip
        # arsive tasiniyordu. `emekli` kalici kural tasimayi ACIKCA reddederken `derle`
        # ayni isi denetimsiz yapiyordu — ayni ilkenin iki uygulamasi celisiyordu.
        # Kural: bulunan kapanis, ARADA BASKA BIR BLOK ACILMADAN gelmis olmali.
        Lk = kod_disi(L)
        eski = None
        for k in range(len(L)):
            m = BLOK_BAS.search(Lk[k])
            if m and oznitelik_coz(m.group(1)).get("konu") == konu:
                s, ic_ice = k + 1, False
                while s < len(L) and not BLOK_SON.search(Lk[s]):
                    if BLOK_BAS.search(Lk[s]):
                        ic_ice = True; break
                    s += 1
                if ic_ice or s >= len(L):
                    print("ATLANDI (konu '%s' blogu KAPANMAMIS / IC ICE — once H10'u duzelt): %s"
                          % (konu, f))
                    eski = "BOZUK"
                    break
                eski = (k, s); break
        if eski == "BOZUK":
            continue
        if eski is None and i is None:
            print("ATLANDI (bolum yok: %s): %s" % (hedef, f)); continue
        # FABLE Y-4: yol SABITTI; devral projesinde fragman gercekte
        # <hafiza_dizini>/gunluk/ altinda oldugu icin "her blogun kaynagi bellidir"
        # vaadi devral'in TAM HEDEF KITLESINDE kiriliyordu (ve hicbir kapi gormuyordu).
        _gunluk_yolu = "%s/gunluk/%s" % (
            "/".join(x for x in rc.get("hafiza_dizini", "arsiv/hafiza")
                     .replace("\\", "/").split("/") if x not in ("", ".")), f)
        # md.7(a): `sahip` ICERIGIN kaynagini soyler, ISARETI KOYANI degil.
        # `derle`nin islediği govde KULLANICININ `not` ile yazdigi fragmandir.
        blok = ['<!-- blok konu="%s" guncel="%s" kaynak="%s" sahip="proje" -->'
                % (konu, meta.get("tarih", bugun()), _gunluk_yolu)]
        # BAGIMSIZ DENETIM 4. TUR (YUKSEK): fragman govdesinde '## ' varsa `derle` blogu
        # yaziyor, ardindan kapi onu "baslik sinirini asiyor" diye BOZUK ilan ediyordu —
        # yani arac KENDI ciktisini reddediyor, proje kilitleniyordu. Blok bir BOLUMUN
        # ICINDE yasar; govdede ikinci duzey baslik yapisal olarak zaten yanlistir.
        # Icerik SILINMEZ, bir duzey INDIRILIR ve kullaniciya soylenir.
        _govde = govde.strip().split("\n")
        _govde_kod = kod_disi(_govde)     # kod citi icindeki ornekler DEGISTIRILMEZ
        _indirilen = 0
        for _gi, _gs in enumerate(_govde):
            if (_gs.startswith("## ") and not _gs.startswith("### ")
                    and _govde_kod[_gi].startswith("## ")):
                _govde[_gi] = "#" + _gs; _indirilen += 1
        if _indirilen:
            print("  NOT: %s icinde %d adet '## ' baslik '### ' yapildi "
                  "(blok bir BOLUMUN icinde yasar; icerik korundu)." % (f, _indirilen))
        # BAGIMSIZ DENETIM 6. TUR: govdede KAPANMAMIS bir kod citi varsa blogun
        # KAPANIS isareti kod bolgesine dusuyor, arac KENDI yazdigi yapiyi bozuk
        # ilan ediyor ve `derle` bir daha calismiyordu (YENI-4 ile ayni sinif).
        # Icerik SILINMEZ: cit KAPATILIR ve kullaniciya soylenir.
        if kod_citi_dengesiz(_govde):
            # BAGIMSIZ DENETIM 7. TUR: kapatici SABIT 3 karakterdi; 4-backtick acilisi
            # 3-backtick ile "kapatiliyor" ve kilit geri geliyordu. _cit()'in kendi
            # kurali: kapanis AYNI karakterden ve EN AZ acilis kadar uzun olmali.
            # Bu yuzden ACIK citi ayni durum makinesiyle bulup onu kullaniyoruz.
            _acik0 = None
            for _gs in _govde:
                _c = _cit(_gs)
                if _c:
                    if _acik0 is None:
                        _acik0 = (_c[0], _c[1])
                    elif _c[0] == _acik0[0] and _c[1] >= _acik0[1] and not _c[2].strip():
                        _acik0 = None
            _kapanis = (_acik0[0] * _acik0[1]) if _acik0 else "```"
            _govde.append(_kapanis)
            print("  NOT: %s icinde KAPANMAMIS kod citi vardi; blok yazilirken KAPATILDI "
                  "(icerik korundu, blok yapisi bozulmasin diye)." % f)
        blok += _govde
        blok += ["<!-- /blok -->"]
        if eski:
            # BAGIMSIZ DENETIM (ORTA-YUKSEK): `emekli` KALICI KURAL tasimayi ACIKCA
            # reddederken, `derle`nin sikistirmasi ayni satirlari denetimsiz arsive
            # tasiyordu — ayni ilkenin iki uygulamasi CELISIYORDU ve iki yanda da kapi
            # yesildi. Ayni koruma buraya da konur; ihlalde fragman ATLANIR.
            _kural = None
            for _s0 in L[eski[0]:eski[1] + 1]:
                _im = kural_isareti_var(_s0, rc["kural_isaretleri"])
                if _im:
                    _kural = (_im, _s0.strip()[:80]); break
            if _kural:
                print("ATLANDI (konu '%s' blogunda KALICI KURAL var — isaret: %s):\n"
                      "  %s\n"
                      "  Sikistirma bu blogu arsive tasirdi; kalici kural tasinamaz.\n"
                      "  Once kurali SABIT CERCEVE'ye tasi, sonra yeniden derle."
                      % (konu, _kural[0], _kural[1]))
                continue
            # ANAHTAR BAZLI SIKISTIRMA: eski blok SILINMEZ, arsive TASINIR + BEYAN EDILIR.
            # (Yoksa H1 "KAYIP" derdi — ve hakli olurdu.) KALEM 1: bu cagri artik
            # ERTELENIR (bkz. yukaridaki not) -- diske DOKUNMAZ, yalniz ne yapilacagini
            # kaydeder; gercek yazma `yaz(y.canli)` basarili olduktan SONRADIR.
            ertele.append((_arsive_tasi, (L[eski[0]:eski[1] + 1],
                          "konu '%s' guncellendi — onceki blok emekli (log-compaction)" % konu)))
            L = L[:eski[0]] + blok + L[eski[1] + 1:]
        else:
            L = L[:i + 1] + [""] + blok + L[i + 1:]
        eklenen_satirlar.extend(blok)
        islenen.append(f)
    # K-SATIR: motorun kendi blogu (sahip="hafiza-kur"); beyan/arsiv ERTELENIR (asagida, `yaz`dan sonra).
    L = _derle_motor_bloklari(y, rc, L, ertele, eklenen_satirlar)
    if eklenen_satirlar:
        # KALEM 1: ERTELENIR (bkz. yukarisi).
        ertele.append((_canli_ekle_beyan, (eklenen_satirlar,
                      "derleme: canliya eklenen bloklar (baseline-sonrasi kapsam)")))
    # son guncelleme damgasi — snapshot'ta DONMUS satir oldugu icin BEYAN EDILIR
    # Fable Y-9: eskiden yalniz ilk 14 satira bakiliyordu. Damga asagi kayarsa `derle`
    # sessizce guncellemeyi birakiyor, H12/H14 zamanla YANLIS-KIRMIZI yaniyordu.
    # H12 tum dosyayi tariyor; `derle`nin daha dar bakmasi tutarsizdi. Artik ikisi de tam dosya.
    for k, s in enumerate(L):
        if s.startswith("> Son guncelleme:") or s.startswith("> Son güncelleme:"):
            yeni_s = tarih_damgasini_guncelle(s, bugun())
            if norm(yeni_s) != norm(s) and os.path.isfile(y.snap):
                for si, ss in enumerate(satirlar(y.snap), 1):
                    if ss.startswith("> Son g"):
                        # KALEM 1: ERTELENIR (bkz. yukarisi).
                        ertele.append((_beyan_duzeltme, (si, norm(ss), norm(yeni_s),
                                      "derleme: son guncelleme damgasi (yapisal, her turda zorunlu)")))
                        break
            L[k] = yeni_s
            break
    yaz(y.canli, "\n".join(L))
    # KALEM 1: yaz() BURAYA KADAR BASARILI dondu -- canli dosya GERCEKTEN
    # guncellendi. Ertelenen arsiv/beyan islemleri ancak SIMDI, KAYDEDILME
    # SIRASIYLA uygulanir (yaz() basarisiz olsaydi `oldur()` -> SystemExit ile
    # buraya hic ulasilmazdi, `ertele` ise BOS kalirdi).
    for _fn, _args in ertele:
        _fn(y, *_args)
    os.makedirs(y.gunluk_ars, exist_ok=True)
    for f in islenen:
        # Fable Y-7: `not` cakismayi yalniz gunluk/'te kontrol ediyordu; ayni-dakika+ayni-konu
        # ikinci fragman, ARSIVDEKI ilkini shutil.move ile SESSIZCE eziyordu. Satir kaybi yok
        # (icerik kompaksiyonla canlida/arsivde yasiyor) ama aracin kendi "log append-only"
        # ilkesi ihlal oluyordu ve HICBIR KAPI bunu gormuyordu. Artik hedefte de ad aranir.
        shutil.move(os.path.join(y.gunluk, f), os.path.join(y.gunluk_ars, _bos_ad(y.gunluk_ars, f)))
    _arsiv_dizini_tazele(y)
    zincir_halka(y, "DERLE", "derleme: %d fragman islendi" % len(islenen))
    print("DERLENDI: %d fragman islendi ve arsive tasindi." % len(islenen))
    kod, cikti = _kapi_kos(kok)
    print(cikti.strip())
    if not _bolum_var:
        # KALEM 2: bolum yoksa (fragman VAR bu dalda) hicbir fragman ISLENEMEZ
        # (ATLANDI satirlari yukarida basildi, degismedi) — exit 2, kapinin
        # kendi hukmunden (exit 1 de olabilirdi) BAGIMSIZ.
        print("\n! '## GUNCEL DURUM' bolumu YOK — derle OLCULEMEDI (bu kosumda hicbir "
              "sey islenemedi); canliya bu basligi ekle.")
        return 2
    if kod != 0:
        print("\n! Kapi FAIL — derleme geri ALINMADI (derleme yikici degil). Bulguyu duzelt.")
    return 0 if kod == 0 else 1

# ---------------------------------------------------------------- emekli

def cmd_emekli(a):
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    m = re.match(r"^(\d+)-(\d+)$", a.aralik or "")
    if not m:
        oldur("Aralik <bas>-<son> bicimindedir (1 tabanli, kapsayici).")
    bas = tamsayi(m.group(1), "aralik baslangici", en_az=1)
    son = tamsayi(m.group(2), "aralik sonu", en_az=1)
    if not a.not_:
        oldur("Gerekcesiz emeklilik YASAK: --not \"neden emekli ediliyor\"")
    # Y-3: hic HAFIZA_*.md yokken bu satir ham IndexError veriyordu.
    if a.hedef:
        hedef_ad = a.hedef
    else:
        adaylar = sorted(f for f in (os.listdir(y.h) if os.path.isdir(y.h) else [])
                         if re.match(r"^HAFIZA_.*\.md$", f))
        if not adaylar:
            oldur("Emeklilik hedefi YOK: %s icinde HAFIZA_*.md bulunamadi.\n"
                  "  Ya --hedef=<dosya> ver, ya once bir arsiv dosyasi ac "
                  "(ornek: %s/HAFIZA_2026-Q3.md)."
                  % (y.h, _rel(y.h, kok)))
        hedef_ad = adaylar[-1]
    # FABLE 3. TUR · B-2 [YUKSEK]: --hedef hicbir konum denetiminden gecmiyordu;
    # `--hedef=../../../KURBAN.md` proje agacinin DISINDAKI bir dosyaya KALICI
    # yaziyor, kapi YESIL ve exit 0 oluyordu (olculdu). Ajanlara talimat verilen
    # bir araçta enjekte edilmis tek bir --hedef, hafizayi disari sizdirabilirdi.
    hedef = cli_yol_coz(kok, hedef_ad, "--hedef", taban=y.h)
    # IC DENETIM (B-6): kacis kapisi yalniz AGAC DISINI kapatmisti; agac ICINDE
    # --hedef CANLI DOSYANIN KENDISI olabiliyordu. Sonuc: satir "arsive tasindi" diye
    # _TASINMA.jsonl'e yaziliyor ama aslinda ayni dosyanin sonuna gidiyor — denetim izi
    # YALAN soyluyor ve sonraki butun H1-KOVA muhasebesi o yalana dayaniyor. Kapi da
    # gormuyordu (hedefte "var" cunku ayni dosya). Hedef bir ARSIV dosyasi olmalidir.
    _hg = os.path.realpath(hedef)
    _yasak = {os.path.realpath(x) for x in
              (y.canli, y.kural, y.plan, y.konular, y.snap, y.cipa, y.zincir,
               y.kova, y.duzelt, y.tasinma, y.korunan, y.yeni)}
    if _hg in _yasak:
        oldur("--hedef bir ARSIV dosyasi olmali; verilen yol canli hafiza ya da bir "
              "DEFTER: %s\n"
              "  Bu hedefe 'tasima' yapmak, denetim izine YALAN yazardi (satir arsive "
              "gitmis gibi kaydedilir, oysa ayni dosyada kalir).\n"
              "  Ornek: --hedef=HAFIZA_01.md" % hedef_ad)
    if not _hg.startswith(os.path.realpath(y.h) + os.sep):
        oldur("--hedef HAFIZA DIZININDE olmali (%s): %s"
              % (_rel(y.h, kok), hedef_ad))
    if not os.path.isfile(hedef):
        oldur("hedef arsiv dosyasi yok: " + hedef_ad)

    yedek = {p: oku(p) for p in [y.canli, hedef, y.tasinma]}
    L = satirlar(y.canli)
    if bas < 1 or son > len(L) or bas > son:
        oldur("aralik disi (dosyada %d satir var)" % len(L))
    kesit = L[bas - 1:son]
    tasinan = [norm(s) for s in kesit if anlamli(s)]
    if not tasinan:
        oldur("secilen aralikta anlamli satir yok")

    # kalici kural emekli edilemez (H7 ile ayni ilke, ONCEDEN engelle)
    for s in tasinan:
        isaret = kural_isareti_var(s, rc["kural_isaretleri"])
        if isaret:
            oldur("KALICI KURAL emekli edilemez (isaret: %s). Evi SABIT CERCEVE'dir.\n"
                  "  Satir: %s" % (isaret, s[:90]))

    yeni_canli = L[:bas - 1] + L[son:]
    yaz(y.canli, "\n".join(yeni_canli))
    _isaret = "<!-- emekli %s · %s -->" % (bugun(), a.not_)
    with open(hedef, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n" + _isaret + "\n")
        f.write("\n".join(kesit).rstrip() + "\n")
    _beyan_yeni_satirlar(y, [_isaret], "emekli: arsiv isaret satiri (arac uretti)")
    with open(y.tasinma, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"t": _dt.datetime.now().isoformat(timespec="seconds"),
                            "hedef": hedef_ad, "not": a.not_, "satirlar": tasinan},
                           ensure_ascii=False) + "\n")
    _halka = zincir_halka(y, "EMEKLI", a.not_, ek={"hedef": hedef_ad, "adet": len(tasinan)})
    _arsiv_dizini_tazele(y)

    kod, cikti = _kapi_kos(kok)
    if kod != 0:
        for p, icerik in yedek.items():
            yaz(p, icerik)
        _zincir_geri_al(y, _halka, "emeklilik kapi FAIL nedeniyle geri alindi")
        sys.stderr.write(cikti + "\n")
        oldur("KAPI FAIL — emeklilik GERI ALINDI (dosyalar eski haline dondu).", 1)
    print("EMEKLI EDILDI: %d satir -> %s (kapi YESIL)" % (len(tasinan), hedef_ad))

def _zincir_geri_al(y, halka, gerekce):
    """Geri alinan islemin zincir izini kapatir. UC deneme, uc ders:

      1) Korlemesine SON satiri sil -> paralel bir oturumun MESRU halkasi silinebiliyordu.
      2) Halkayi KIMLIGIYLE sil -> halka ORTADA kalmissa hash bagi KALICI koptu; `muhur`
         onaramiyordu, proje kilitleniyordu.
      3) Her zaman TERS HALKA at -> zincir saglam kaliyor ama ters halka, kullanicinin
         O ANDAKI (hatali) durumunu muhurluyor; hatasini duzeltince kapi kirmizi yaniyordu.

    Dogrusu ikisinin BIRLESIMI: halka HALA SONUNCUYSA (yani araya kimse yazmamis)
    guvenle geri sarilir — islem hic olmamis gibi. Aradan yazan olmussa SILINMEZ,
    ters halka atilir; orada kirmizi yanmasi DOGRUDUR (gercekten olagandisi bir sey oldu)."""
    if os.path.isfile(y.zincir):
        sat = [s for s in oku(y.zincir).split("\n") if s.strip()]
        if sat:
            try:
                sonuncu = json.loads(sat[-1]).get("halka")
            except ValueError:
                sonuncu = None
            if sonuncu == halka:
                yaz(y.zincir, "\n".join(sat[:-1]) + ("\n" if sat[:-1] else ""))
                return
    sys.stderr.write("UYARI: geri alinan halkanin USTUNE baska halka yazilmis "
                     "(paralel oturum?). Zincir SILINMIYOR; ters halka atiliyor.\n")
    zincir_halka(y, "GERI_ALMA", gerekce, ek={"geri_alinan": halka})

def _kapi_kos(kok):
    # -X utf8 ZORUNLU: Windows'ta cocuk surecin stdout kodlamasi varsayilan olarak cp1254'tur;
    # biz utf-8 okudugumuz icin '·' ve '—' bozuk cikardi (Windows sinamasinda olculdu).
    ortam = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__), "kapi", "--kok=" + kok],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=ortam)
    return r.returncode, (r.stdout or "") + (r.stderr or "")

# ---------------------------------------------------------------- karar (ADR)

def cmd_karar(a):
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    os.makedirs(y.kararlar, exist_ok=True)
    mevcut = adr_listesi(y)
    no = (max([k["no"] for k in mevcut]) + 1) if mevcut else 1
    baslik = a.baslik
    if not baslik:
        oldur("--baslik zorunlu")
    konu = slug(a.konu) if a.konu else slug(baslik)
    yerini = "-"
    if a.yerine:
        # Y-3: `--yerine=abc` ham ValueError veriyordu.
        yerine_no = tamsayi(a.yerine, "--yerine", en_az=1)
        eski = [k for k in mevcut if k["no"] == yerine_no]
        if not eski:
            oldur("--yerine ile verilen karar yok: %s (mevcut: %s)"
                  % (a.yerine, ", ".join("%04d" % k["no"] for k in mevcut) or "hic karar yok"))
        yerini = "%04d" % yerine_no
    ad = "%04d-%s.md" % (no, slug(baslik))
    p = os.path.join(y.kararlar, ad)
    yaz(p, SAB_ADR.format(no=no, baslik=baslik, t=bugun(), konu=konu, yerini=yerini))
    if a.yerine:
        ep = os.path.join(y.kararlar, eski[0]["dosya"])
        t = oku(ep)
        t = re.sub(r"^durum:.*$", "durum: yerine-gecildi", t, count=1, flags=re.M)
        t = re.sub(r"^yerine-gecen:.*$", "yerine-gecen: %04d" % no, t, count=1, flags=re.M)
        yaz(ep, t)
        print("YERINE GECILDI: %s -> %s" % (eski[0]["dosya"], ad))
    _karar_dizini_yaz(y)
    print("KARAR: kararlar/" + ad)
    print("  Doldur: Baglam · Karar · Alternatifler · BEDELLER · Dogrulama")
    print("  Kabul edince: durum: kabul  (kabul edilmis ADR bir daha DUZENLENMEZ)")

def _karar_dizini_yaz(y):
    ks = adr_listesi(y)
    sat = ["# KARAR DIZINI (uretilir — elle duzenleme)", "",
           "> `durum: kabul` olanlar BUGUN GECERLI olan kararlardir.", ""]
    sat.append("| No | Baslik | Durum | Konu | Yerine gecen |")
    sat.append("|---|---|---|---|---|")
    for k in ks:
        m = k["meta"]
        sat.append("| [%04d](%s) | %s | %s | %s | %s |" %
                   (k["no"], k["dosya"], m.get("baslik", "-"), m.get("durum", "-"),
                    m.get("konu", "-"), m.get("yerine-gecen", "-")))
    yaz(os.path.join(y.kararlar, "0000-DIZIN.md"), "\n".join(sat) + "\n")

# ---------------------------------------------------------------- muhur

def cmd_muhur(a):
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    if not a.gerekce or len(a.gerekce.strip()) < 15:
        oldur("GEREKCESIZ MUHUR YASAK (en az 15 karakter).")
    h = zincir_halka(y, "MUHUR", a.gerekce.strip())
    print("MUHURLENDI: " + h[:16] + "...")

# ---------------------------------------------------------------- beyan yardimcisi

def _beyan_duzeltme(y, snap_no, eski, yeni, gerekce):
    d = defter_liste(y.duzelt, "duzeltmeler", {"satir": (int, str), "eski": str, "yeni": str})
    for kayit in d["duzeltmeler"]:
        if kayit["satir"] == snap_no:
            if norm(kayit.get("yeni", "")) == norm(yeni):
                return
            kayit.setdefault("gecmis", []).append(kayit["yeni"])
            kayit["yeni"] = yeni
            kayit["gerekce"] = gerekce
            yaz(y.duzelt, json.dumps(d, ensure_ascii=False, indent=1) + "\n")
            return
    d["duzeltmeler"].append({"satir": snap_no, "eski": eski, "yeni": yeni,
                             "gerekce": gerekce, "gecmis": []})
    yaz(y.duzelt, json.dumps(d, ensure_ascii=False, indent=1) + "\n")

def _beyan_yeni_satirlar(y, satir_listesi, gerekce):
    """Aracin KENDI urettigi (canliya AIT OLMAYAN) satirlari `_YENI_SATIRLAR.txt`'ye
    beyan eder. IC DENETIM (B-4): `kur`/`devral`in yazdigi arsiv iskeleti hicbir yerde
    beyan edilmiyordu ve --siki modda daha ILK kurulumdan itibaren sahte-pozitif
    uretiyordu. Bu satirlar CANLIDA olmayacagi icin `ek_canli`ya YAZILMAZ."""
    yeni = [norm(x) for x in satir_listesi if anlamli(x)]
    if not yeni:
        return
    with open(y.yeni, "a", encoding="utf-8", newline="\n") as f:
        f.write(";; %s — %s\n" % (bugun(), gerekce))
        for x in yeni:
            f.write(x + "\n")

def _canli_ekle_beyan(y, yeni_satirlar, gerekce):
    """FABLE BULGU 1'IN KAPATILMASI.

    Eskiden: cipa yalniz `kur`/`devral` aninda donuyordu. Kurulumdan SONRA eklenen her
    satir H1 ve H1-KOVA kapsaminin DISINDAYDI -> silinince BUTUN KAPILAR SESSIZ GECIYORDU.
    Uzun omurlu bir projede canli icerigin neredeyse tamami kurulumdan sonra eklenir;
    yani sistemin merkezi vaadi ('kaybolmadi bir TEST SONUCUDUR') icerigin cogunlugu
    icin gecerli DEGILDI.

    Artik: canliya eklenen her satir iki deftere birden yazilir —
      _YENI_SATIRLAR.txt -> H1 (birlesim) o satiri BEKLER
      _KOVA.json/ek_canli -> H1-KOVA o satirin CANLIDA durmasini BEKLER
    Beyansiz silinirse H1 'KAYIP', canlidan arsive beyansiz tasinirsa H1-KOVA 'KACMIS' der.
    Mesru cikis yollari: `emekli` ve `derle` sikistirmasi (ikisi de _TASINMA.jsonl'e beyan eder)."""
    yeni_satirlar = [norm(s) for s in yeni_satirlar if anlamli(s)]
    if not yeni_satirlar:
        return
    snap_ms = cok_kume(anlamli_satirlar(y.snap)) if os.path.isfile(y.snap) else {}
    # snapshot'ta ZATEN varsa "yeni" diye beyan etme (H1 bunu kayip-maskeleme sayar)
    beyan = [s for s in yeni_satirlar if s not in snap_ms]
    if beyan:
        with open(y.yeni, "a", encoding="utf-8", newline="\n") as f:
            f.write(";; %s — %s\n" % (bugun(), gerekce))
            for s in beyan:
                f.write(s + "\n")
    kv = defter_yukle(y.kova, {"satirlar": {}})
    metin_listesi(kv.get("ek_canli", []), "_KOVA.json", "ek_canli")
    kv.setdefault("ek_canli", []).extend(yeni_satirlar)
    yaz(y.kova, json.dumps(kv, ensure_ascii=False, indent=1) + "\n")


def _arsive_tasi(y, kesit, not_metni, hedef_ad=None):
    """Canlidan cikarilan satirlari arsive EKLER + _TASINMA.jsonl'e BEYAN EDER."""
    tasinan = [norm(s) for s in kesit if anlamli(s)]
    if not tasinan:
        return None
    hedef_ad = hedef_ad or sorted(f for f in os.listdir(y.h)
                                  if re.match(r"^HAFIZA_.*\.md$", f))[-1]
    _isaret = "<!-- emekli %s · %s -->" % (bugun(), not_metni)
    with open(os.path.join(y.h, hedef_ad), "a", encoding="utf-8", newline="\n") as f:
        f.write("\n" + _isaret + "\n")
        f.write("\n".join(kesit).rstrip() + "\n")
    _beyan_yeni_satirlar(y, [_isaret], "derle: arsiv isaret satiri (arac uretti)")
    with open(y.tasinma, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"t": _dt.datetime.now().isoformat(timespec="seconds"),
                            "hedef": hedef_ad, "not": not_metni, "satirlar": tasinan},
                           ensure_ascii=False) + "\n")
    return hedef_ad



# ---------------------------------------------------------------- BLOKLASTIR

# Bloklastirmaya KAPALI bolumler:
#  - kural evi: kalici kural ASLA sikistirilmaz (H7 ile ayni ilke)
#  - karar gunlugu: kronolojik ekle-only, anahtar bazli sikistirma uygulanmaz
#  - arsiv dizini: uretilen bolum
KAPALI_BOLUM = ["KARAR GUNLUGU", "ARSIV DIZINI"]

# Bir bolumun basligi bunlardan BIRINI iceriyorsa, .hafizarc ne derse desin
# ASLA bloklastirilmaz. Gerekce: bloklastirmak o bolumu anahtar-bazli sikistirmaya
# acar; bir gun ayni konuda yeni blok gelirse ESKI blok arsive tasinir. Kirmizi
# cizgi/kalici kural icin bu KABUL EDILEMEZ — gorunurlugu olur (H7 dersi).
# Yanlis tarafa hata yapmayi tercih ediyoruz: fazladan atlamak zararsiz (bolum
# oldugu gibi kalir), fazladan bloklamak tehlikeli.
KURAL_EVI_ANAHTARLARI = ["KIRMIZICIZGI", "SABITCERCEVE", "KURAL", "PROTOKOL",
                         "TALIMAT", "DEGISMEZ", "ZORUNLU", "ILKE", "SINIR",
                         # FABLE Y-2: anlamca kirmizi-cizgi olan Turkce basliklar liste
                         # disindaydi ve BLOKLANACAK sayiliyordu.
                         "DEGISMEYEN", "ANAYASA", "YASAK", "TAVIZ", "ODUN",
                         "PAZARLIKSIZ", "MUTLAK", "ASLA", "DOKUNULMAZ", "SART",
                         "AKIT", "TAAHHUT", "GARANTI", "SOZLESME"]

def cmd_bloklastir(a):
    """Devralinan bir projedeki MEVCUT bolumleri geriye donuk blok isaretine alir.

    ICERIGE DOKUNMAZ: yalnizca her bolumun basina/sonuna gorunmez isaret satiri EKLER.
    Hicbir satir silinmez, tasinmaz, yeniden yazilmaz. Eklenen satirlar
    _YENI_SATIRLAR.txt'ye BEYAN EDILIR (cipa/baseline SIFIRLANMAZ).
    Once KURU PROVA calisir; --uygula verilmedikce diske hicbir sey yazilmaz.
    """
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    L = satirlar(y.canli)
    kapali = [basliksal(x) for x in KAPALI_BOLUM] + [bas_anahtar(x) for x in rc["kural_evi_bolumleri"]]

    # bolumleri cikar
    bolumler = []
    for i, s in enumerate(L):
        if s.startswith("## "):
            j = i + 1
            while j < len(L) and not L[j].startswith("## "):
                j += 1
            bolumler.append((i, j, s.rstrip()))

    plan, atlanan = [], []
    kullanilan = set()
    Lk = kod_disi(L)          # Y-8: ornek/belge satirlari gercek blok sayilmasin
    for i, j, bas in bolumler:
        govde = [k for k in range(i + 1, j) if anlamli(L[k])]
        if any(BLOK_BAS.search(Lk[k]) for k in range(i, j)):
            atlanan.append((bas, "zaten bloklu")); continue
        if any(k in bas_anahtar(bas) for k in [bas_anahtar(x) for x in KAPALI_BOLUM]):
            atlanan.append((bas, "kapali bolum (kronolojik/uretilen)")); continue
        if any(bas_anahtar(x) == bas_anahtar(bas) for x in rc["kural_evi_bolumleri"]):
            atlanan.append((bas, "KURAL EVI (yapilandirma) — asla sikistirilmaz")); continue
        if any(k in bas_anahtar(bas) for k in KURAL_EVI_ANAHTARLARI):
            atlanan.append((bas, "KURAL EVI (baslik anahtari) — asla sikistirilmaz")); continue
        # ANLAMSAL AG (kelime listesi sonlu ve atlatilabilir): govdesinde kural isareti
        # GECEN her bolum de kural evi sayilir. Yanlis tarafa hata yapiyoruz: fazladan
        # atlamak zararsiz, fazladan bloklamak tehlikeli.
        govde_metni = "\n".join(L[i + 1:j])
        isaretli = [im for im in rc["kural_isaretleri"]
                    if re.search(r"(?<![A-Z0-9_])" + re.escape(basliksal(im)) + r"(?![A-Z0-9_])",
                                 basliksal(govde_metni))]
        if isaretli:
            atlanan.append((bas, "KURAL EVI (govdede '%s' isareti) — asla sikistirilmaz"
                            % isaretli[0])); continue
        if not govde:
            atlanan.append((bas, "bos")); continue
        ham = re.sub(r"^#+\s*", "", bas)
        ham = re.sub(r"[\(\u2014\u2013-].*$", "", ham).strip() or ham
        konu = "-".join(slug(ham).split("-")[:4]) or "bolum"
        n = 2
        while konu in kullanilan:
            konu = "%s-%d" % (konu[:36], n); n += 1
        kullanilan.add(konu)
        plan.append({"bas": bas, "i": i, "j": j, "konu": konu, "satir": len(govde)})

    print("=== BLOKLASTIRMA — %s ===" % ("UYGULAMA" if a.uygula else "KURU PROVA (hicbir sey yazilmadi)"))
    print("\nBLOKLANACAK (%d bolum):" % len(plan))
    for p0 in plan:
        print("  %-52s -> konu=%-28s (%d satir)" % (p0["bas"][:52], p0["konu"], p0["satir"]))
    print("\nATLANAN (%d bolum):" % len(atlanan))
    for b, n0 in atlanan:
        print("  %-52s -- %s" % (b[:52], n0))
    if not plan:
        print("\nYapilacak is yok."); return 0
    if not a.uygula:
        print("\nUygulamak icin: hafiza.py bloklastir --uygula")
        print("NOT: konu adlari baslikitan turetildi. Yanlis buldugun varsa ONCE bolum basligini")
        print("     duzelt ya da uyguladiktan sonra blok satirindaki konu= degerini elle degistir")
        print("     (ve KONULAR.md'yi guncelle).")
        return 0

    # --- UYGULA ---
    yedek = os.path.join(y.h, "_BLOKLASTIRMA_ONCESI_%s.md" % bugun())
    shutil.copyfile(y.canli, yedek)
    # FABLE Y-1: geri-alma yedegi _KOVA.json'u KAPSAMIYORDU. `_canli_ekle_beyan` kapidan
    # ONCE ek_canli'ya yaziyordu; kapi FAIL'de canli geri aliniyor ama kova geri alinmiyordu
    # -> proje, asil sorun cozuldukten SONRA BILE kalici kirmizida kaliyordu, ve arac
    # "dosyalar eski haline dondu" diye YANLIS rapor veriyordu. Yedek artik TUM yazilan
    # dosyalari kapsar (yazdigin her dosyayi yedekle kurali).
    onceki = {p0: oku(p0) for p0 in [y.canli, y.yeni, y.konular, y.kova]}
    eklenen = []
    for p0 in sorted(plan, key=lambda x: -x["i"]):      # SONDAN basa: indeksler kaymasin
        bas_satir = ('<!-- blok konu="%s" guncel="%s" kaynak="devir" sahip="proje" -->'
                     % (p0["konu"], bugun()))      # md.7(a): icerik PROJENIN, yalniz isaret eklendi
        son_satir = "<!-- /blok -->"
        son = p0["j"]
        while son > p0["i"] + 1 and not anlamli(L[son - 1]):
            son -= 1                                    # sondaki bos satirlar blogun DISINDA kalsin
        L = L[:son] + [son_satir] + L[son:]
        L = L[:p0["i"] + 1] + [bas_satir] + L[p0["i"] + 1:]
        eklenen += [bas_satir, son_satir]
    yaz(y.canli, "\n".join(L))
    _canli_ekle_beyan(y, eklenen,
                      "bloklastirma: yalniz ISARET satiri eklendi, icerik degismedi")
    kt = oku(y.konular).rstrip("\n")
    bilinen = set(re.findall(r"^\|\s*([a-z0-9-]+)\s*\|", kt, re.M))
    for p0 in plan:
        if p0["konu"] not in bilinen:
            kt += "\n| %s | %s (devirde bloklastirildi) |" % (p0["konu"], p0["bas"].lstrip("# ").strip()[:60])
    yaz(y.konular, kt + "\n")
    _halka = zincir_halka(y, "BLOKLASTIRMA",
                          "devralinan bolumler geriye donuk bloklandi (%d)" % len(plan))

    kod, cikti = _kapi_kos(kok)
    if kod != 0:
        for p0, ic in onceki.items():
            yaz(p0, ic)
        _zincir_geri_al(y, _halka, "bloklastirma kapi FAIL nedeniyle geri alindi")
        sys.stderr.write(cikti + "\n")
        oldur("KAPI FAIL — bloklastirma GERI ALINDI (dosyalar eski haline dondu). Yedek: %s"
              % _rel(yedek, kok), 1)
    print("\nUYGULANDI: %d bolum bloklandi · yedek: %s" % (len(plan), _rel(yedek, kok)))
    print(cikti.strip())
    return 0

# ---------------------------------------------------------------- DEVRAL

ONCEKI_IZ_ADLARI = ("_CIPA.json", "_ZINCIR.jsonl", "_KOVA.json", "_KAYNAK.md",
                    "_DUZELTMELER.json", "_TASINMA.jsonl", "_KORUNAN.json")

def onceki_kurulum_izleri(kok, canli_p=None):
    """Bu dizinde DAHA ONCE bir hafiza kurulumu olduguna dair TUM izler.

    UCUNCU TASARIM (ilk ikisi denetimde kirildi):
      1. deneme — capa `_CIPA.json`'a baglandi: tek `rm _CIPA.json` ile asildi.
      2. deneme — `devral`a SABIT YOLLU ("arsiv/hafiza", ".../v2") yetim kontrolu:
         uc ayri yoldan asildi (`rm -rf`, `mv`, ozel `hafiza_dizini`) VE mesru bir v1
         devralmasini TAMAMEN kilitledi (kur ve devral birbirini gosteren kapali dongu).

    KABUL: yazma erisimi olan biri HER capayi silebilir; bunu dosya tabanli bir duzende
    ENGELLEMEK mumkun degil. O yuzden artik ENGELLEMIYORUZ — GORUNMEZ KILINMASINI
    engelliyoruz. Iz TUM AGACTA (sabit yolda degil) aranir; bulunan her sey yeni
    zincirin GENESIS halkasina ve CANLI HAFIZAYA kalici olarak yazilir. Saldirganin
    izi silmesi icin korumaya calistigi metnin KENDISINI bozmasi gerekir."""
    izler = []
    haric = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
    for r0, d0, f0 in os.walk(kok):
        d0[:] = [d for d in d0 if d not in haric]
        for f in f0:
            if f in ONCEKI_IZ_ADLARI or re.match(r"^_KAYNAK.*\.md$|^HAFIZA_.*\.md$", f):
                izler.append(_rel(os.path.join(r0, f), kok))
    # Canli hafizanin KENDISI de iz tasir: `derle`nin yazdigi blok isaretleri
    # kaynak= alaniyla eski hafiza dizinini gosterir. Dosyalar silinse de bu kalir.
    if canli_p and os.path.isfile(canli_p):
        try:
            for m in re.finditer(r'kaynak="([^"]+)"', oku(canli_p)):
                if "/gunluk/" in m.group(1):
                    izler.append("canli hafizada blok kaynagi: " + m.group(1))
                    break
        except SystemExit:
            pass
    return sorted(set(izler))

# ------------------------------------------------------------------ devir kesfi
# BITTI md.6 (15 Agu 2026): `devral`in kesfi YALNIZ `*HAFIZA.md`/`MEMORY.md`
# taniyordu. `CLAUDE.md`·`AGENTS.md`·`DURUM.md`·`memory-bank/`·`.cursor/rules/`
# GORUNMUYORDU; eslesme yoksa kesif sessizce `PROJE_HAFIZA.md`ye dusup BOS bir
# defter aciyor ve projenin GERCEK hafizasini yok sayiyordu. CIFT DEFTER boyle
# dogar ve olculebilirligin kendisini bitirir.
#
# TEK EV: `--kesif` (kuru prova) de, YAZAN yol da AYNI tabloyu okur. Iki tablo
# iki ayri hukum demektir; bu projede o sinif zaten bir kez isirdi (kur/devral
# iz deseni ayrismasi, sat. ~2672).
DEVIR_ROLLERI = ("canli", "kural_evi", "gunluk", "indeks", "disarida")

# md.9 (Onur kilidi 16 Agu 2026): KAPSAM DISI roller — TANINIR, envantere ve
# kesif raporuna GIRER, ama durma hukmunde `canli` defter adayi olarak KOMUTLA
# ONERILMEZ. Gerekce OLCULDU (22/22 `memory-bank/` deposu, 16 Agu kapsam
# karari): o kumede defter imzasi yalniz `progress.md` (9/22) ve
# `activeContext.md` (7/22) tasiyor; geri kalani 0/18-0/21 durgun tanitim
# metni (`projectbrief.md` ort. 1.868 B). Hepsini aday yapmak, kullaniciya
# durgun bir tanitim dosyasini "canli defter" diye ONERIRDI.
# 🔴 SESSIZ KIRPMA DEGIL: kapsam disi birakilanlarin SAYISI hukumde acikca
# yazilir (doktrin 2 — olculemeyene/atlanana "temiz" denmez).
DEVIR_KAPSAM_DISI_ROLLER = ("disarida",)

# (DESEN, ROL) — desen KOK-GORELI yola '/' ayracla ve BUYUK HARFE cevrilmis
# haliyle uygulanir. SIRA ONEMLI: ilk eslesen kazanir.
#   canli     : projenin CANLI hafiza defteri (v2 buraya yazar)
#   kural_evi : kalici kural/protokol evi (rotasyona GIRMEZ)
#   gunluk    : durum/ilerleme defteri (bayatlar, rotasyona girer)
#   indeks    : baska dosyalara isaret eden dizin/indeks
#   disarida  : TANINIR ama v2 ad alaninin DISINDA kalir (baska aracin ad alani)
# SINIR (gizlenmez): `indeks` rolunun TABLODA deseni YOKTUR — yalniz `--esle`
# ile elle atanir. Uydurma bir desen eklemek yerine rol bos birakildi.
DEVIR_ADAPTORU = (
    (r"^PROJE_HAFIZA\.MD$",                  "canli"),
    (r"^MEMORY\.MD$",                        "canli"),
    (r"^[^/]*HAFIZA\.MD$",                   "canli"),
    (r"^CLAUDE\.MD$",                        "kural_evi"),
    (r"^AGENTS\.MD$",                        "kural_evi"),
    (r"^GEMINI\.MD$",                        "kural_evi"),
    (r"^\.CURSORRULES$",                     "kural_evi"),
    (r"^\.CURSOR/RULES/[^/]+$",              "kural_evi"),
    (r"^\.GITHUB/COPILOT-INSTRUCTIONS\.MD$", "kural_evi"),
    (r"^DURUM\.MD$",                         "gunluk"),
    (r"^BORCLAR\.MD$",                       "gunluk"),
    # OLU MANTIK KACINMASI: `.*\.JSONL$` seklindeki bir YAKALA-HEPSI deseni,
    # olcut (b)'nin `.jsonl` yarisini OLCULEMEZ kilardi — hicbir `.jsonl` asla
    # "taninmayan" olamaz, dolayisiyla o dal hic atesleneMEZ. Adlandirilmis
    # defterler taninir, geri kalan `.jsonl` OLCULEMEDI'ye duser.
    (r"^_ZINCIR\.JSONL$",                    "gunluk"),
    (r"^PROJE_RADAR\.JSONL$",                "gunluk"),
    (r"^MEMORY-BANK/[^/]+$",                 "disarida"),
)

# `--esle` anahtari -> rol. Kisa ad ('kural') da kabul edilir.
DEVIR_ESLE_ANAHTARLARI = {
    "canli": "canli", "kural": "kural_evi", "kural_evi": "kural_evi",
    "gunluk": "gunluk", "indeks": "indeks", "disarida": "disarida",
}


def devir_rolu(rel):
    """kok-goreli yol -> ROL ya da None. Tablonun TEK okuyucusu."""
    u = rel.replace(os.sep, "/").upper()
    for desen, rol in DEVIR_ADAPTORU:
        if re.match(desen, u):
            return rol
    return None


def _devir_adaylari(kok):
    """Kesfin BAKTIGI yuzey (gizlenmez): kok dosyalari + UC bilinen alt yuzey.
    Agacin tamami TARANMAZ — buyuk projede hem maliyet hem gurultu."""
    out = []
    try:
        for f in sorted(os.listdir(kok)):
            if os.path.isfile(os.path.join(kok, f)):
                out.append(f)
    except OSError:
        pass
    for alt in ("memory-bank", ".cursor/rules"):
        d = os.path.join(kok, *alt.split("/"))
        if os.path.isdir(d):
            try:
                for f in sorted(os.listdir(d)):
                    if os.path.isfile(os.path.join(d, f)):
                        out.append(alt + "/" + f)
            except OSError:
                pass
    if os.path.isfile(os.path.join(kok, ".github", "copilot-instructions.md")):
        out.append(".github/copilot-instructions.md")
    return out


def devir_esle_coz(kok, ham):
    """`--esle canli=DURUM.md,kural=CLAUDE.md` -> {rol: dosya}. KULLANICI KILIDI.

    Her deger `cli_yol_coz`dan gecer: B-2/B-3 gecidi burada da gecerlidir
    (mutlak yol, '..' ve agac disina bakan symlink REDDEDILIR)."""
    if not ham:
        return {}
    roller = " · ".join(sorted(set(DEVIR_ESLE_ANAHTARLARI)))
    out = {}
    for parca in ham.split(","):
        parca = parca.strip()
        if not parca:
            continue
        if "=" not in parca:
            oldur("--esle bicimi: rol=dosya[,rol=dosya] (gelen: %r)\n  Roller: %s"
                  % (parca, roller))
        anahtar, dosya = parca.split("=", 1)
        anahtar, dosya = anahtar.strip().lower(), dosya.strip()
        if anahtar not in DEVIR_ESLE_ANAHTARLARI:
            oldur("--esle: bilinmeyen rol %r\n  Roller: %s" % (anahtar, roller))
        if not dosya:
            oldur("--esle: `%s=` bos birakilamaz" % anahtar)
        cli_yol_coz(kok, dosya, "--esle")
        rol = DEVIR_ESLE_ANAHTARLARI[anahtar]
        d = dosya.replace(os.sep, "/")
        if rol in out and out[rol] != d:
            oldur("--esle: `%s` rolu IKI KEZ verildi (%s, %s)" % (rol, out[rol], d))
        out[rol] = d
    return out


def devir_kesfi(kok, esleme=None, kaynaklar=None):
    """(envanter, olculemedi) — DETERMINIST.

    envanter  : [(rel, rol, kaynak)]  kaynak: 'tablo' | 'esle' | 'rc'
    olculemedi: tablonun TANIMADIGI KOK `.md`/`.jsonl` dosyalari — SESSIZCE
                ATLANMAZ (doktrin 2: olculemeyene 'temiz' denmez)."""
    esleme = esleme or {}
    kaynaklar = kaynaklar or {}
    ters = dict((d, r) for r, d in esleme.items())
    envanter, olculemedi = [], []
    for rel in _devir_adaylari(kok):
        r = rel.replace(os.sep, "/")
        if r in ters:
            envanter.append((r, ters[r], kaynaklar.get(ters[r], "esle")))
            continue
        rol = devir_rolu(r)
        if rol:
            envanter.append((r, rol, "tablo"))
        elif "/" not in r and re.search(r"\.(?:md|jsonl)$", r, re.I):
            olculemedi.append(r)
    for dosya in sorted(ters):                 # kilitlenip DISKTE OLMAYAN
        if not any(e[0] == dosya for e in envanter):
            envanter.append((dosya, ters[dosya], kaynaklar.get(ters[dosya], "esle")))
    envanter.sort(key=lambda e: (DEVIR_ROLLERI.index(e[1])
                                 if e[1] in DEVIR_ROLLERI else len(DEVIR_ROLLERI),
                                 e[0].upper()))
    return envanter, sorted(olculemedi)


def _devir_desen_sirasi(rel):
    u = rel.replace(os.sep, "/").upper()
    for i, (desen, _rol) in enumerate(DEVIR_ADAPTORU):
        if re.match(desen, u):
            return i
    return len(DEVIR_ADAPTORU)


def devir_rol_adaylari(envanter, rol):
    """Bir rolu ustlenen dosyalar: once `--esle` kilidi, sonra TABLO SIRASI,
    sonra alfabetik. (Alfabetik tek basina yanlis olurdu: `AGENTS.md`,
    `CLAUDE.md`den ONCE gelir ve tablonun bilincli onceligini bozardi.)"""
    return [e[0] for e in sorted(
        [x for x in envanter if x[1] == rol],
        key=lambda e: (0 if e[2] == "esle" else 1,
                       _devir_desen_sirasi(e[0]), e[0].upper()))]


def devir_canli_adaylari(envanter, esleme=None, canli_arg=None):
    """`canli` rolunu ustlenen dosyalar — SIRA v2.4.1'deki ile AYNI:
    once `PROJE_HAFIZA.md`, sonra alfabetik (os.listdir SIRASIZ oldugu icin)."""
    esleme = esleme or {}
    adaylar = [rel for rel, rol, _k in envanter if rol == "canli"]
    adaylar.sort(key=lambda f: (f.upper() != "PROJE_HAFIZA.MD", f.upper()))
    for kilit in (esleme.get("canli"), canli_arg):     # KULLANICI KILIDI one gecer
        if kilit:
            adaylar = [kilit] + [x for x in adaylar if x != kilit]
    return adaylar


# md.9 (Onur kilidi 16 Agu 2026): KAPSAM ICI/DISI ayrimi + durma hukmunun
# govdesi — TEK EV: `cmd_devral`in sisirmesini onlemek icin buraya cikarildi
# (diger `devir_*` yardimcilari gibi). Capa disiplinini bozmaz: `_md8_ayrim`
# adi ve tek-girintili atama BIREBIR korunur (hukum_ayrimi_mutanti.py:223 m2
# bu satiri arar); cagiran taraf (`cmd_devral`) `if not adaylar:` in HEMEN
# UZERINDE kalir (devral_kesif_mutanti.py:274 M-3 iki bitisik satiri arar).
def devir_kapsam_ayir(envanter):
    """envanter -> (kapsam_ici, kapsam_disi). `disarida` KAPSAM DISIDIR."""
    ici = [e for e in envanter if e[1] not in DEVIR_KAPSAM_DISI_ROLLER]
    disi = [e for e in envanter if e[1] in DEVIR_KAPSAM_DISI_ROLLER]
    return ici, disi


def devir_durma_govdesi(kok, envanter):
    """Durma hukmunun govdesi: (ayrim_cumlesi, secenek_bloku).

    OLCULDU (yedi agac, salt okuma, cikis 2 / diske sifir bayt; alti agacta
    hukum GOVDESI BIREBIR AYNIYDI): motor tanidigi dosyalari ADIYLA envantere
    basiyor, sonra AYNI ekranda `canli=<dosya>` YER TUTUCUSU birakiyordu —
    bildigi seyi komuta koymuyordu (trpc'de yedi `.cursor/rules/*.mdc`).
    Dahasi CIFT DEFTERI onlemek icin DURMUS arac, taninmis dosyalar ekranda
    dururken 2. SIRADA ikinci defter acmayi oneriyordu.
    KAPSAM (16 Agu karari): `disarida` KAPSAM DISIDIR — komutla ONERILMEZ.
    Taslak olcut ("taninan dosya varsa adlarini komutta bas") `memory-bank`
    agacinda OLCULDU ve DELIKTI: alti dosyanin altisi da TANINIYOR, o olcut
    durgun `projectbrief.md`'yi canli defter diye ONERIRDI.
    ADDITIVE: kapsam ici aday YOKKEN (hal 1 ve hal 3) secenek blogu ve cikis
    kodu BIREBIR bugunku metindir; degisen yalniz ayrim cumlesidir.
    md.10 (Onur kilidi 17 Agu 2026): hal-2 dalinin sayisi/rol listesi `ici`den
    gelir, `envanter`den DEGIL — envanter = ici + disi oldugu icin `envanter`
    kullanmak kapsam disi dosyalari da sayip "biri gercek defter OLABILIR"
    iddiasina katiyordu (SAYI + ROL BULASMASI); ayni ekranda kirpma notuyla
    CELISEN bir hukumdu. Hal-3 dalinda `envanter` KASITLI kalir: orada `ici`
    bos, `envanter == disi`, cumle zaten kapsam disi hakkinda konusuyor.
    """
    ici, disi = devir_kapsam_ayir(envanter)
    _md8_ayrim = ("HIC dosya TANINMADI — bu agacta hafiza adayi yok."
                  if not envanter else
                  "AMA %d dosya BASKA rollerde TANINDI (%s) — envanter yukarida; "
                  "biri projenin gercek defteri OLABILIR."
                  % (len(ici),
                     ", ".join(sorted(set(e[1] for e in ici))))
                  if ici else
                  "AMA %d dosya TANINDI (%s) — hepsi KAPSAM DISI: baska bir aracin\n"
                  "  ad alaninda yasiyorlar ve hicbiri canli defter olarak "
                  "onerilmez."
                  % (len(envanter),
                     ", ".join(sorted(set(e[1] for e in envanter)))))
    secenek = [("Var olan defteri KILITLE : python hafiza.py devral "
                "--esle canli=%s --kok=\"%s\"" % (e[0], kok)) for e in ici]
    if not secenek:                  # hal 1 ve 3: bugunku YER TUTUCU aynen kalir
        secenek = ["Var olan defteri KILITLE : python hafiza.py devral "
                   "--esle canli=<dosya> --kok=\"%s\"" % kok]
    secenek.append("Gercekten YENI defter ac : python hafiza.py devral "
                   "--esle canli=PROJE_HAFIZA.md --kok=\"%s\"" % kok)
    secenek.append("Once yalnizca BAK (yazmaz): python hafiza.py devral "
                   "--kesif --kok=\"%s\"" % kok)
    blok = "\n".join("   %d. %s" % (i + 1, s) for i, s in enumerate(secenek))
    if ici and disi:                 # md.9-c: SESSIZ KIRPMA YASAK — sayi yazilir
        blok += ("\n  (%d dosya KAPSAM DISI (%s) oldugu icin aday olarak "
                "listelenmedi.)" % (len(disi), ", ".join(sorted(set(e[1] for e in disi)))))
    return _md8_ayrim, blok


def devir_kesif_bas(kok, envanter, olculemedi):
    """Kesif raporu — `--kesif` ve YAZAN yol AYNI metni basar."""
    print("  taranan yuzey     : kok dosyalari + memory-bank/ + .cursor/rules/"
          " + .github/copilot-instructions.md")
    _etiket = {"esle": "   (--esle kilidi)", "rc": "   (%s kaydi)" % RC_AD}
    if envanter:
        for rel, rol, kaynak in envanter:
            print("  %-9s : %s%s" % (rol, rel, _etiket.get(kaynak, "")))
    else:
        print("  taninan dosya     : (yok)")
    for rel in olculemedi:
        print("  OLCULEMEDI — tanimadim: %s" % rel)
    if not olculemedi:
        print("  OLCULEMEDI        : (yok — kokteki her .md/.jsonl tanindi)")


# ------------------------------------------------ devral GIRIS KAPISI (26 Eyl 2026)
# Is emri: "devral GIRIS KAPISI" (Cowork olcumu, 26 Eyl 2026), SIK A — tek gercek
# DISKTIR. Iki yardimci da `cmd_devral`in DISINDA durur: govdeye gomulseler
# `cmd_devral`in CC capasi (faz0/karmasiklik_mutanti.py) 99'dan kayardi (olculdu:
# 101-104); cagri noktasi dal eklemez.

def _devral_zorunlu_diskten(kok, canli_p, rc):
    """KALEM 1 — `zorunlu_bolumler` canli YAZILDIKTAN SONRA diskten turetilir.

    OLCULDU (temiz Linux, uid 1001, pallets/click; yerelde Windows'ta tekrarlandi):
    `devral --esle canli=PROJE_HAFIZA.md` YENI defteri sablondan yaziyordu (8 gercek
    `## ` basligi) ama liste, dosya YAZILMADAN once taranan basliklardan geliyordu —
    yeni defterde okunacak baslik yok, liste BOS. Zincir: H3 fiilen olu -> H15 kalici
    FAIL -> `kapi` hic yesillenmiyor -> `isir` exit 4. Aracin sundugu tek cikis
    `politika_gerekce` BEYANIYDI: gevsetmeyi kullanici degil ARAC yapmisti ve
    kullaniciya imzalatiyordu.

    Basliklar ONCEKI tarama ile AYNI bicimde (birebir, susleriyle, `rstrip`)
    okunur; canli zaten basliklarini tasiyorsa liste AYNI cikar ve `.hafizarc`
    YENIDEN YAZILMAZ — mevcut devir yollari bayt-ayni kalir. SIRA: DEVIR zincir
    halkasindan ONCE cagrilir; halka `.hafizarc`in SHA'sini tasir, sonrasi H0'i
    kirar (olculdu). ELENEN: kur'un sabit listesini kopyalamak (IKI KAYNAK dogar,
    dosyada diakritikli / listede ASCII) · H15 olcutunu gevsetmek (kusuru gizler)."""
    _yazim_sonrasi = [s.rstrip() for s in satirlar(canli_p) if s.startswith("## ")]
    if _yazim_sonrasi == rc["zorunlu_bolumler"]:
        return
    rc["zorunlu_bolumler"] = _yazim_sonrasi
    yaz(os.path.join(kok, RC_AD), json.dumps(rc, ensure_ascii=False, indent=2) + "\n")
    print("  zorunlu bolumler  : DISKTEN turetildi (%d baslik, yazimdan SONRA okundu)"
          % len(_yazim_sonrasi))


# TRIYAJ'in bolum maddeleri: (bolum, madde metni). Metin, 26 Eyl oncesi KOSULSUZ
# basilan iki maddenin metnidir; degisen yalniz NE ZAMAN basildigidir.
_TRIYAJ_BOLUM_MADDELERI = (
    ("## ARSIV DIZINI",
     ("[H6] 'ARSIV DIZINI bolumu yok': 6 Eyl kilidinden beri devral bunu artik KENDI icin"
      " diskte var olan basliklar VARKEN force EKLEMEZ (diskteki gercek ustundur) —")),
    ("## GUNCEL DURUM",
     ("[H17] '## GUNCEL DURUM bolumu YOK': bu bolum olmadan `not`/`derle` dongusu\n"
      "      CALISAMAZ (yazilan fragmanlar canliya hic girmez) —")),
)


def _devral_triyaj_bolum(kok, L, no):
    """KALEM 2 — TRIYAJ'in 'bolum yok' maddeleri YAZMA SONRASI canlidan basilir.

    OLCULDU: bu maddeler KOSULSUZ basiliyordu; devral'in KENDI yazdigi defterde iki
    bolum de varken "[H6] ... yok" / "[H17] ... YOK" deyip `bolum-kur` oneriyordu,
    `bolum-kur` da "0 bolum eklendi" diyordu — yabancinin gordugu ILK cikti kendini
    yalanliyordu (OKUNMADAN HUKUM sinifi). Artik her madde, `L` (yazim bittikten
    sonra diskten okunan canli) o bolumu GERCEKTEN tasimiyorsa basilir. Olcut, H6'nin
    ve `bolum-kur`un kullandigi `_bolum_araligi`dir — iki hukum ayrisamaz. Madde
    numarasi `no`dan baslayip ardisik artar (bosluk birakmaz)."""
    for bolum, madde in _TRIYAJ_BOLUM_MADDELERI:
        if _bolum_araligi(L, bolum)[0] is not None:
            continue
        print("   %d. %s" % (no, madde))
        print("      CIKIS YOLU: python hafiza.py bolum-kur --kok=\"%s\"" % kok)
        no += 1


def cmd_devral(a):
    """ILERLEMIS bir projeyi v2'ye DEVRALIR (kurulum degil, devir).

    Farki: (1) mevcut sistemi TANIR ve ona DOKUNMAZ — ikinci cipa/zincir acmaz,
    v1 defterlerine yazmaz; kendi ad alanini kullanir. (2) Yapilandirmayi diskteki
    GERCEKTEN turetir (basliklar, arsiv turleri, tavan) — varsayimla ilk gun kirmizi
    seli uretmez. (3) Canli dosyayi ONCE yedekler. (4) Sonunda TRIYAJLI devir raporu verir.
    """
    _asistan_coz(a)                             # P3: bilinmeyen anahtar exit 2, HICBIR yazimdan once
    kok = os.path.abspath(a.kok or os.getcwd())
    if not os.path.isdir(kok):
        oldur("kok yok: " + kok)
    _asistan_yazilabilir(kok, getattr(a, "kesif", False))    # P3.1 K4: yazilabilirlik yazimdan ONCE (kuru prova yazmaz)
    # --- KESIF (md.6) — TEK EV: kuru prova da yazan yol da BURAYI okur -------
    esleme = devir_esle_coz(kok, getattr(a, "esle", None))
    if a.canli and esleme.get("canli") and esleme["canli"] != a.canli.replace(os.sep, "/"):
        oldur("--canli ve --esle canli= CELISIYOR (%s / %s) — birini sec."
              % (a.canli, esleme["canli"]))
    kaynaklar = dict((r, "esle") for r in esleme)
    # KURULU projede `--kesif` bir TESHIS aracidir: `.hafizarc`ta KAYITLI roller
    # o projenin gercek kilitleridir. Onlari yok sayip "canli YOK" basmak, BEYAN
    # ile GERCEGI ayirmak olurdu — bu projede o sinif zaten isirdi.
    if getattr(a, "kesif", False) and os.path.isfile(os.path.join(kok, RC_AD)):
        _rc = rc_oku(kok)
        for _rol, _alan in (("canli", "canli"), ("kural_evi", "kural_evi_dosya")):
            if _rc.get(_alan) and _rol not in esleme:
                esleme[_rol] = _rc[_alan].replace(os.sep, "/")
                kaynaklar[_rol] = "rc"
    envanter, olculemedi = devir_kesfi(kok, esleme, kaynaklar)
    adaylar = devir_canli_adaylari(envanter, esleme, a.canli)
    if getattr(a, "kesif", False):
        # KURU PROVA: tek bayt YAZMAZ, cikis 0. `.hafizarc` VARKEN de kosar —
        # kurulu bir projede "motor bu agaci NASIL gordu" sorusu bir TESHIS
        # sorusudur ve yazma yolu zaten kapalidir.
        print("=== DEVIR — kesif (KURU PROVA: hicbir sey yazilmaz) ===")
        devir_kesif_bas(kok, envanter, olculemedi)
        devir_karar_ozeti(kok)
        if adaylar:
            print("  secilecek canli   : %s" % adaylar[0])
        else:
            print("  secilecek canli   : YOK — yazan kosum DURUR "
                  "(`--esle canli=<dosya>` ile kilitle)")
        print("  (yazmak icin `--kesif` olmadan kos)")
        _asistan_kesif(kok, envanter)           # P3: yazacagi dosyalari + hallerini basar, yazmaz
        print("  gitattributes     : %s -> %s" % (_GA_AD, _ga_hal(kok)[0].lower()))     # KALEM GA: yazacagi blogun hali (yazmaz)
        return 0
    if os.path.isfile(os.path.join(kok, RC_AD)):
        oldur(RC_AD + " ZATEN VAR — bu proje kurulu/devralinmis. Devir bir kez yapilir.\n"
              "  Motorun bu agaci NASIL gordugunu gormek icin (yazmaz):\n"
              "    python hafiza.py devral --kesif --kok=\"%s\"" % kok)
    # IC DENETIM (Y-6): `.hafizarc` silinip `devral` kosularak her tahrif aklaniyordu.
    # `devral` yalnizca .hafizarc'in YOKLUGUNA bakiyordu; oysa diskte bir v2 KURULUMU
    # (cipa + zincir + kova) duruyorsa bu "devralinacak eski sistem" DEGIL, YETIM
    # KALMIS BIR v2'dir ve uzerine yeni capa atmak aklamadir.
    print("=== DEVIR — kesif ===")
    devir_kesif_bas(kok, envanter, olculemedi)
    # --- DURMA KURALI (md.6-c, Onur kilidi 15 Agu 2026) ---------------------
    # TEK kosul: TANINAN `canli` YOK ise DUR.
    # Ilk yazim "canli YOK **ve** taninmayan aday VAR" seklinde VE'liydi ve
    # OLCULDU: DELIK. `CLAUDE.md` + `DURUM.md` tasiyan gercek bir projede
    # (Momentum · Is-Portfolyo) her iki dosya da TANINDIGI icin "taninmayan aday"
    # kumesi BOS kalir; VE'li kosul atesleneMEZ ve motor gene BOS defter acardi.
    # Yani olcut, ugruna yazildigi iki ornegi ISKALIYORDU.
    # ADDITIVE: taninan `canli` VARSA akis bugunku gibidir; mevcut projeler
    # etkilenmez. Yeni defteri ACMAK hala mumkun — ama artik KILITLE istenir.
    # --- md.8: DURMA HUKMU IKI HALI AYIRT EDER (Onur kilidi 16 Agu 2026) -----
    # OLCULDU (50 + 22 gercek public depo, salt okuma): "kokte HIC hafiza adayi
    # yok" (flask) ile "alti dosyalik CANLI bir `memory-bank/` TANINDI ama
    # hicbiri `canli` rolunde degil" (BookSwap) hali BIREBIR AYNI hukmu
    # basiyordu — dort ayri agacta durma blogunun sha'si ayniydi. Arac BILDIGI
    # seyi hukmune koymuyordu; kullanici "hafizami bulamadi" diye okuyordu.
    # Not: bu satir `if not adaylar:` in USTUNDE durur — M-3'un capasi
    # (`if not adaylar:` + hemen ardindan gelen `oldur("DEVIR DURDU`) IKI
    # BITISIK SATIRDIR, araya girmek onu kirar (CI #58 boyle kirmizi yandi).
    # ADDITIVE: tek satir eklenir, mevcut hukum metni ve cikis kodu degismez.
    # --- md.9: GORUNURLUK — hukum BILDIGINI KOMUTA KOYAR (Onur kilidi 16 Agu) -
    # govde `devir_durma_govdesi`ye TASINDI (asagida, kaynak: md.9 brief).
    # ADDITIVE: kapsam ici aday YOKKEN (hal 1 ve hal 3) secenek blogu ve cikis
    # kodu BIREBIR bugunku metindir; degisen yalniz ayrim cumlesidir.
    _md8_ayrim, _md9_blok = devir_durma_govdesi(kok, envanter)
    if not adaylar:
        oldur("DEVIR DURDU — bu agacta `canli` rolunu ustlenen TANINAN dosya YOK.\n"
              "  %s\n"
              "  BOS bir defter ACMIYORUM: projenin hafizasi baska bir dosyada\n"
              "  yasiyor olabilir ve IKI DEFTER olculebilirligin kendisini bitirir.\n"
              "  Envanter yukarida. Birini sec:\n"
              "%s"
              % (_md8_ayrim, _md9_blok))
    # --- md.7(c): COKLU `canli` UYARI DEGIL KAPI (Onur kilidi 15 Agu) ----
    # Olculdu: bugune kadar motor "birden cok aday" diye UYARIYOR, sonra ilkini
    # secip CIKIS 0 veriyordu; oteki defter oksuz kaliyordu. Iki canli defter,
    # urunun tek vaadi olan olculebilirligi bitirir — bu, `canli` YOK halinden
    # daha az degil DAHA COK zararlidir. Kullanici kilidi (--canli / --esle)
    # varsa akis bugunku gibi surer.
    if a.canli is None and not esleme.get("canli") and len(adaylar) > 1:
        oldur("DEVIR DURDU — `canli` rolunu ustlenen TANINAN %d dosya var:\n"
              "  %s\n"
              "  Birini KENDIM SECMIYORUM: iki canli defter, olculebilirligin\n"
              "  kendisini bitirir ve secmeyen taraf sessizce oksuz kalir.\n"
              "  Kilitle: python hafiza.py devral --esle canli=<dosya> --kok=\"%s\"\n"
              "  Once bak: python hafiza.py devral --kesif --kok=\"%s\""
              % (len(adaylar), ", ".join(adaylar), kok, kok))
    canli_ad = adaylar[0]
    # B-2/B-3 ile ayni gecit: --canli de kok agacinda kalmak zorunda.
    canli_p = cli_yol_coz(kok, canli_ad, "--canli")
    if os.path.lexists(canli_p) and not duzenli_dosya(canli_p):
        oldur("CANLI HAFIZA YOLU DUZENLI DOSYA DEGIL: %s\n"
              "  Dizin, FIFO, kirik link ya da link dongusu olabilir. "
              "--canli ile baska bir dosya ver ya da yolu duzelt." % canli_p)
    yeni_dosya = not os.path.isfile(canli_p)
    print("  canli hafiza      : %s%s" % (canli_ad, "  (YOK — olusturulacak)" if yeni_dosya else ""))

    # 2) mevcut hafiza sistemi var mi?
    eski_h = os.path.join(kok, "arsiv", "hafiza")
    eski_izler = []
    if os.path.isdir(eski_h):
        # Fable (kozmetik): `kur`un iz deseni _KOVA.json'u iceriyordu, `devral`inki
        # icermiyordu -> yalniz _KOVA.json kalmis bir v1, "sistem yok" sanilabiliyordu.
        eski_izler = [f for f in os.listdir(eski_h)
                      if re.match(r"^_KAYNAK.*\.md$|^_ZINCIR\.jsonl$|^HAFIZA_.*\.md$"
                                  r"|^_KOVA\.json$|^_CIPA\.json$", f)]
    devralinan = bool(eski_izler)
    hdir_rel = "arsiv/hafiza/v2" if devralinan else "arsiv/hafiza"
    print("  mevcut sistem     : %s" % ("VAR (%d iz) — DOKUNULMAYACAK" % len(eski_izler) if devralinan else "yok"))
    print("  v2 ad alani       : %s" % hdir_rel)
    # AKLAMA GORUNURLUGU (B-1): TUM agacta onceki kurulum izi ara. Bulunanlar
    # engellenmez — GENESIS halkasina ve CANLI HAFIZAYA kalici olarak yazilir.
    tum_izler = onceki_kurulum_izleri(kok, canli_p)
    if tum_izler:
        print("  ! ONCEKI KURULUM IZI: %d (yeni capa bunu KAYDA GECIRECEK)" % len(tum_izler))
        for _i in tum_izler[:4]:
            print("      - %s" % _i)
        if len(tum_izler) > 4:
            print("      … +%d iz daha" % (len(tum_izler) - 4))

    # 3) basliklar (SUSLEMELERIYLE BIRLIKTE, birebir)
    basliklar = []
    if not yeni_dosya:
        basliklar = [s.rstrip() for s in satirlar(canli_p) if s.startswith("## ")]
    print("  bulunan bolum     : %d" % len(basliklar))

    # 4) arsiv turleri (diskten)
    turler = []
    ars = os.path.join(kok, "arsiv")
    if os.path.isdir(ars):
        turler = sorted(d for d in os.listdir(ars)
                        if os.path.isdir(os.path.join(ars, d)) and d != "hafiza")
    print("  arsiv turleri     : %s" % (", ".join(turler) if turler else "(yok)"))

    # 5) devralinan eski arsiv dosyalari (H1 birlesimine girecek)
    ek = []
    for r0, d0, f0 in os.walk(ars if os.path.isdir(ars) else kok):
        d0[:] = [d for d in d0 if d not in (".git", "node_modules", "__pycache__")]
        for f in f0:
            if re.match(r"^HAFIZA_.*\.md$", f):
                rel = _rel(os.path.join(r0, f), kok)
                # Fable (kozmetik): duz startswith 'arsiv/hafiza-eski/...' yolunu da
                # v2 ad alani sanardi. Dizin SINIRI arayarak karsilastir.
                if not (rel == hdir_rel or rel.startswith(hdir_rel + "/")):
                    ek.append(rel)
    print("  devralinan arsiv  : %d dosya" % len(ek))
    karar_dizini = devir_karar_ozeti(kok)       # K-YOL: projenin KENDI karar dizini (dosyalara dokunulmaz)

    # 6) kural evi tahmini: kural isareti ZATEN gecen bolumler
    isaretler = VARSAYILAN_RC["kural_isaretleri"]
    kural_evi, mevcut_bolum = [], None
    if not yeni_dosya:
        for s in satirlar(canli_p):
            if s.startswith("## "):
                mevcut_bolum = s.rstrip()
            elif mevcut_bolum and any(basliksal(i) in basliksal(s) for i in isaretler):
                if mevcut_bolum not in kural_evi:
                    kural_evi.append(mevcut_bolum)
    if not yeni_dosya:
        for s in satirlar(canli_p):
            if s.startswith("## ") and any(k in bas_anahtar(s) for k in KURAL_EVI_ANAHTARLARI):
                if s.rstrip() not in kural_evi:
                    kural_evi.append(s.rstrip())
    print("  kural evi bolumu  : %d (isaretten + baslik anahtarindan)" % len(kural_evi))

    # 7) tavan: mevcut boyutun uzerinde bir yerden basla (ilk gun H2 kirmizi olmasin)
    bayt = os.path.getsize(canli_p) if not yeni_dosya else 0
    tavan = max(60, int((bayt / 1024.0) * 1.20) + 5)
    # BAGIMSIZ DENETIM: cok buyuk bir hafizayi devralinca tavan 1000'i asiyor ve H15
    # aninda "POLITIKA GEVSETILMIS" diyordu; cikis yolu da yoktu (emekli kapi kirmizi
    # oldugu icin hep geri aliyordu). Artik devir, gevsekligi KENDI BEYAN EDER.
    politika_gerekce = {}
    if tavan > 1000:
        politika_gerekce["tavan_kb"] = (
            "devralinan canli hafiza %.0f KB idi; tavan devir aninda buna gore kuruldu. "
            "Kucultme yolu: hafiza.py emekli ... — kuculdukce tavani da dusur." % (bayt / 1024.0))
    print("  canli boyut/tavan : %.1f KB / %d KB%s"
          % (bayt / 1024.0, tavan, "  (H15'e BEYAN yazildi)" if politika_gerekce else ""))

    rc = {
        "surum": SURUM, "ad": a.ad or os.path.basename(kok.rstrip(os.sep)),
        "canli": canli_ad,
        # md.6: kural evi de KESIFTEN gelir (CLAUDE.md · AGENTS.md · GEMINI.md …).
        # Hicbiri yoksa v2.4.1'deki varsayilan aynen korunur.
        "kural_evi_dosya": (devir_rol_adaylari(envanter, "kural_evi") or ["CLAUDE.md"])[0],
        "tavan_kb": tavan, "bayatlik_gun": 30,
        # BAGIMSIZ DENETIM 6. TUR: hic '## ' baslik yoksa VARSAYILANA dusuluyor ve
        # dosyada OLMAYAN 6 bolum birden isteniyordu -> devral'in kendi sozu ("varsayimla
        # ilk gun kirmizi seli uretmez") ihlal. Baslik yoksa ZORUNLU BOLUM DE YOKTUR;
        # eksikleri asagida devral'in KENDISI ekler. Bu deger GECICIDIR: nihai liste
        # yazim bittikten sonra diskten okunur (_devral_zorunlu_diskten, 26 Eyl).
        "zorunlu_bolumler": basliklar or [],
        "kural_evi_bolumleri": kural_evi or VARSAYILAN_RC["kural_evi_bolumleri"],
        "kural_isaretleri": isaretler,
        "arsiv_turleri": turler or VARSAYILAN_RC["arsiv_turleri"],
        "kanonik_artefakt": "",
        "politika_gerekce": politika_gerekce,
        "hafiza_dizini": hdir_rel,
        "ek_arsiv_dosyalari": sorted(ek),
    }
    rc.update(_devral_karar_rc(karar_dizini))   # K-YOL: ADR'siz projede BOS -> .hafizarc bayt-bayt eskisi
    rc.update(_asistan_rc_devral())             # P3: `--asistan` verildiyse opt-in kaydi (yoksa {})
    y = Y(kok, rc)
    # `devral` yol tiplerini hic dogrulamiyordu (bagimsiz denetim: canli dosya DIZIN ya da
    # link dongusu -> ham IsADirectoryError/OSError).
    # SIRA ONEMLI: yol dogrulamasi kilitten ONCE kosar, cunku kilit_al()
    # os.makedirs(y.h) yapar — y.h bir dosya/kirik link ise ham FileExistsError
    # uretirdi ve bu dogrulamanin verdigi TEMIZ hukum kaybolurdu.
    yol_on_kontrol(y, dizinler=(y.h, y.gunluk, y.gunluk_ars, y.kararlar),
                   dosyalar=_korunacak_dosyalar(y, rc))
    # A-1 (PAKETLEME SONRASI IC DENETIM, v2.4.1): v2.4 `devral`a CANLI HAFIZAYA
    # yazan YENI bir yol ekledi (CAPA DEVRI blogu) ve o yolu kilit disiplininin
    # DISINDA birakti. Olculdu: kilit baskasindayken `devral` exit 0 veriyor ve
    # canli hafizayi degistiriyordu — ayni kilit altinda `not`/`muhur` duruyor.
    # Kilit .hafizarc YAZILMADAN once alinir; aksi halde yaris penceresi kalir.
    # AYRICA (A-1'in kenari): `devral` kilidini YENI ad alaninda alacagi icin
    # ESKI ad alanindaki bir yazari goremez; agactaki her kilit sayilir.
    for _k in agactaki_kilitler(kok):
        _kp = os.path.join(kok, *_k.split("/"))
        _sahip = ""
        try:
            _sahip = oku(_kp).strip()[:120]
        except SystemExit:
            pass
        oldur("BASKA BIR YAZMA ISLEMI SURUYOR (kilit: %s)\n"
              "  %s\n"
              "  Tani: %s\n"
              "  `devral` canli hafizaya YAZAR (CAPA DEVRI blogu); ayni anda iki "
              "yazma KAYIP GUNCELLEME uretir.\n"
              "  Oteki islem bittiginde yeniden dene."
              % (_k, _sahip, _kilit_tanisi(_sahip, _k)))
    kilit_al(y)
    yaz(os.path.join(kok, RC_AD), json.dumps(rc, ensure_ascii=False, indent=2) + "\n")
    os.makedirs(y.h, exist_ok=True)
    os.makedirs(y.gunluk, exist_ok=True)
    os.makedirs(y.gunluk_ars, exist_ok=True)
    os.makedirs(y.kararlar, exist_ok=True)

    print("\n=== DEVIR — yazim ===")
    if yeni_dosya:
        yaz(canli_p, SAB_CANLI.format(ad=rc["ad"], t=bugun(), tavan=tavan))
        print("  canli hafiza olusturuldu")
    else:
        yed = os.path.join(y.h, "_DEVIR_ONCESI_%s.md" % bugun())
        shutil.copyfile(canli_p, yed)
        print("  YEDEK: %s" % _rel(yed, kok))

    # ZORUNLU BOLUMLER: devral, diskte OLMAYAN bir bolumu ISTEMEZ — eksikse KENDI EKLER.
    # BAGIMSIZ DENETIM 6. TUR: hic '## ' basligi olmayan eski bir hafizada devral
    # varsayilana dusuyor ve ilk gun 7 bulgulu kirmizi sel uretiyordu; oysa devral'in
    # sozu tam tersi. Artik iskelet EKLENIR ve rc gercege uydurulur.
    L = satirlar(canli_p)
    # 'Son guncelleme' satiri H12/H14'un CIPASIDIR; yoksa iki tazelik kapisi da olcemez.
    # Bu bir ICERIK degil, ISKELET satiridir — devral eksikse ekler.
    if not any(re.search(r"Son g[uü]ncelleme:", x) for x in L):
        _ek = "> Son guncelleme: %s" % bugun()
        _i0 = 1 if (L and L[0].startswith("# ")) else 0
        L = L[:_i0] + [_ek] + L[_i0:]
        print("  'Son guncelleme' satiri EKLENDI (H12/H14 cipasi)")
    # KALEM 1 (Onur kilidi 6 Eyl 2026, IS_EMRI_DEVRAL.md): OLCULDU — bu dongu
    # rc["zorunlu_bolumler"]i (basliklar or [] ile YUKARIDA turetilmisti) DEGIL,
    # VARSAYILAN_RC'yi kullaniyordu. Sonuc: canlida ZATEN '## ' basligi olan bir
    # projede bile SABIT 7 bolum (ARSIV DIZINI DAHIL) BOS ICERIK olarak
    # yaziliyordu (Momentum: DURUM.md 8186->8537 B, gercekte olculdu) —
    # devral'in KENDI sozu ("diskteki gercek, varsayilana yeglenir") ihlal
    # ediliyordu.
    # DUZELTME: canlida baslik ZATEN VARSA (basliklar dolu) o basliklar rc'ye
    # ZATEN gectigi icin L'de TANIM GEREGI mevcuttur; BASKA HICBIR SEY force
    # EKLENMEZ (b) — '## ARSIV DIZINI' ISTISNASI (c) da bu kola GIRMEZ: motor
    # ONU BILE dayatmiyor, cunku o da kullanicinin GERCEK dosyasina eklenen bir
    # BOLUMDUR ve (a) ilkesi ("diskteki gercek, varsayilana yeglenir") ondan da
    # UST GELIR. Basliksiz (taze) canlida (basliklar bos) eski davranis
    # BIREBIR korunur (d): VARSAYILAN_RC'nin 7 bolumu de eklenir — burada
    # '## ARSIV DIZINI'nin (motorun URETTIGI blok, kullanici icerigi DEGIL)
    # gerekcesi ayrica GORULUR olur (c).
    _bolum_adaylari = [] if basliklar else list(VARSAYILAN_RC["zorunlu_bolumler"])
    _eklenen_bolum = []
    for _b in _bolum_adaylari:
        if _bolum_araligi(L, _b)[0] is None:
            L += ["", _b, ""]
            _eklenen_bolum.append(_b)
            if _b == "## ARSIV DIZINI":
                print("  ISTISNA: '## ARSIV DIZINI' eklendi — bu bolum KULLANICI icerigi "
                      "DEGIL, motorun uretip _arsiv_dizini_tazele ile doldurdugu bloktur.")
    if _eklenen_bolum or not os.path.isfile(canli_p) or "\n".join(L) != oku(canli_p):
        yaz(canli_p, "\n".join(L))
        rc["zorunlu_bolumler"] = rc["zorunlu_bolumler"] + _eklenen_bolum
        yaz(os.path.join(kok, RC_AD), json.dumps(rc, ensure_ascii=False, indent=2) + "\n")
        print("  eksik zorunlu bolum EKLENDI (%d): %s"
              % (len(_eklenen_bolum), ", ".join(b0[3:] for b0 in _eklenen_bolum[:4])))
    # 26 Eyl (devral GIRIS KAPISI, KALEM 1): son soz DISKINDIR — yeni acilan canlida
    # yukaridaki liste bos kaliyordu. Zincir halkasindan ONCE (bkz. yardimci).
    _devral_zorunlu_diskten(kok, canli_p, rc)
    _devral_karar_blogu(y, rc, canli_p)         # K-YOL: cipa'dan ONCE (devir tabanina girer)

    for p0, ilk in [(y.duzelt, '{\n  "duzeltmeler": []\n}\n'),
                    (y.yeni, ";; Beyan edilen YENI satirlar (yorum oneki \';;\')\n"),
                    (y.tasinma, ""), (y.korunan, '{\n  "bloklar": []\n}\n')]:
        if not os.path.isfile(p0):
            yaz(p0, ilk)
    if not [f for f in (os.listdir(y.h) if os.path.isdir(y.h) else [])
            if re.match(r"^HAFIZA_.*\.md$", f)]:
        _ars = ["# ARŞİV 01 (v2) — devirden sonra emekli edilen satırlar",
                "> Buraya YALNIZ `hafiza.py emekli` ve `hafiza.py derle` yazar."]
        yaz(os.path.join(y.h, "HAFIZA_01.md"), "\n".join(_ars) + "\n")
        _beyan_yeni_satirlar(y, _ars, "devir: arsiv iskeleti (arac uretti)")
    _arsiv_dizini_tazele(y)

    # CAPA DEVRI kaydi CIPADAN ONCE yazilir: boylece satir CIPAYA girer ve silinmesi
    # H1 "KAYIP" verir. Saldirgan bu satiri yok etmek icin korumaya calistigi metnin
    # KENDISINI bozmak zorunda kalir. Engelleyemedigimiz seyi GIZLENEMEZ kiliyoruz.
    if tum_izler:
        _L = satirlar(canli_p)
        _blok = ["", "<!-- capa-devri %s -->" % bugun(),
                 "> **CAPA DEVRI (%s):** bu dizinde onceki bir hafiza kurulumunun %d izi "
                 "bulundu ve YENI bir capa atildi. Yeni denetim izi bu tarihten ONCESINI "
                 "KAPSAMAZ; oncesi icin surum kontrolune bak."
                 % (bugun(), len(tum_izler)),
                 "<!-- /capa-devri -->"]
        _i0 = _bolum_araligi(_L, "## GUNCEL DURUM")[0]
        _L = (_L[:_i0] + _blok + _L[_i0:]) if _i0 is not None else (_L + _blok)
        yaz(canli_p, "\n".join(_L))
        print("  CAPA DEVRI canli hafizaya KALICI olarak yazildi (cipaya girer)")

    # CIPA: devir anindaki canli hafiza = bundan sonra KAYBOLMAYACAK taban
    shutil.copyfile(canli_p, y.snap)
    yaz(y.cipa, json.dumps({"dosya": "_KAYNAK.md", "sha": sha_dosya(y.snap),
                            "tarih": bugun(), "surum": SURUM, "devir": True},
                           ensure_ascii=False, indent=2) + "\n")
    Lsnap = satirlar(y.snap)
    yaz(y.kova, json.dumps({"satirlar": {str(i + 1): "CANLI"
                                         for i, s in enumerate(Lsnap) if anlamli(s)}},
                           ensure_ascii=False, indent=1) + "\n")
    if not os.path.isfile(y.plan):
        plan = SAB_PLAN
        if turler:
            plan += "\n## Bu projede tespit edilen seriler\n\n"
            for t0 in turler:
                n = len(os.listdir(os.path.join(ars, t0)))
                plan += "- `arsiv/%s` — %d dosya · tur kapaninca TASINIR, silinmez\n" % (t0, n)
        yaz(y.plan, plan)
    if not os.path.isfile(y.konular):
        yaz(y.konular, SAB_KONULAR)
    if not os.path.isfile(y.kural):
        yaz(y.kural, "# %s — KALICI PROTOKOL\n%s\n> Bu dosya her oturumda yüklenir.\n"
                     % (rc["ad"], _ISARETCI % rc["canli"]))
    else:
        _isaretci_oneri(y, rc)
    _asistan_uygula(y)                          # P3: `--asistan` verilmediyse HICBIR sey yapmaz
    _devral_karar_konusu(y, rc)                 # K-YOL: DEVIR halkasindan ONCE (politika dosyasi yukte)
    _dnot = "ilerlemis proje devralindi (%s)" % hdir_rel
    if tum_izler:
        _dnot += (" — DIKKAT: bu dizinde ONCEKI bir kurulumun %d izi vardi; "
                  "yeni capa ONCEKI DENETIM IZINI KAPSAMAZ" % len(tum_izler))
    zincir_halka(y, "DEVIR", _dnot,
                 ek=_devral_ek(y, {"onceki_kurulum_izi": tum_izler[:20]} if tum_izler else {}))   # + devralma_tarihi/proje_son_t (H14 muafiyeti)
    print("  cipa + defterler + zincir kuruldu (%s)" % hdir_rel)
    _gitkeep_yaz(y)
    _gitattributes_uygula(y)                    # KALEM GA: devir raporundaki `kapi`dan ONCE (yoksa H21 yersiz uyarir)

    print("\n=== DEVIR RAPORU — kapi (salt okuma) ===")
    kod, cikti = _kapi_metni(kok)
    print(cikti.strip())
    print("\n=== TRIYAJ ===")
    print("  Bu ilk kosumda KIRMIZI gormek NORMALDIR: kapilar mevcut daginikligi olcuyor.")
    print("  Sirayla:")
    print("   1. [H4] bulgular: hafiza olmayan bir dosyaya gonderiyor -> ya yolu duzelt ya satiri guncelle.")
    print("      'TASINMIS' notlari bulgu DEGILDIR (dosya arsivde bulundu).")
    print("   2. [H7] bulgular: kalici kural rotasyona giren bolumde yasiyor -> ya kurali")
    print("      SABIT CERCEVE'ye tasi, ya o bolumu .hafizarc'ta kural_evi_bolumleri'ne ekle.")
    print("   3. [H10] KONULAR.md tanimsiz: bloklara konu etiketi eklenirken sozluge de ekle.")
    print("   4. [H13] plansiz seri: SAKLAMA_PLANI.md'ye satir ekle.")
    print("      (3-4: KONULAR.md/SAKLAMA_PLANI.md/.hafizarc duzenledikten sonra `muhur \"gerekce\"` — yoksa [H0] MUHURSUZ"
          " + devralma muafiyeti de duser, [H14] ILERIDE FAIL geri gelir.)")
    # 26 Eyl (devral GIRIS KAPISI, KALEM 2): 5./6. maddeler artik KOSULLU — yazim
    # bittikten sonra diskteki canli okunur (bkz. yardimci).
    _devral_triyaj_bolum(kok, satirlar(canli_p), 5)
    print("  Mevcut sisteme (v1) DOKUNULMADI: eski cipa, zincir ve defterler oldugu gibi duruyor.")
    print("\n  Kapi yesillenince: python hafiza.py isir --kok=\"%s\"" % kok)
    return 0

# ---------------------------------------------------------------- bolum-kur

# KALEM 1 (besli-paket/IS_EMRI_BOLUM_KUR.md, 13 Eyl 2026): `devral`, diskteki
# basliklar VARKEN `zorunlu_bolumler`i force EKLEMEZ (6 Eyl kilidi "diskteki
# gercek ustundur" — bkz. yukarida `cmd_devral`). Bir proje `## GUNCEL DURUM`
# HIC tasimadan devralinirsa bu dongu HIC BASLAYAMAZ: `derle` hedef bulamayip
# fragmani sessizce ATLAR, H17/H6 kosulsuz kirmizi kalir. `devral` KENDISI
# degismez (dokunulmazlar listesi); cozum bu AYRI, ACIK komuttur.
# (26 Eyl, devral GIRIS KAPISI: `devral`da yalniz `.hafizarc` turetimi ve triyaj
# maddeleri duzeldi; bolum EKLEME davranisi ve bu komutun aday listesi AYNEN.)
#
# Aday listesi BILEREK `rc["zorunlu_bolumler"]`den TURETILMEZ: o liste
# `devral` aninda MEVCUT basliklardan turetilir ve bir Momentum sinifi
# projede `## GUNCEL DURUM` HIC icermez (OLCULDU: besli-paket/
# IS_EMRI_BOLUM_KUR.md dogrulanmasi — gercek bir `devral --esle` sonrasi
# `.hafizarc`'ta bu liste 3 oge tasiyordu, hicbiri GUNCEL DURUM degildi).
# O listeden turetilen bir komut, tam da duzeltmesi gereken projede HICBIR
# SEY EKLEMEZ (REDDEDILEN alternatif — bkz. M-3). Bunun yerine `derle`nin
# GERCEKTEN yazdigi hedefler (`BOLUM_HEDEF` degerleri) + H6'nin istedigi
# '## ARSIV DIZINI' kullanilir -- ikisi de motorun SABIT KODLU ihtiyaclaridir,
# proje basina DEGISMEZ.
_BOLUM_KUR_ADAYLARI = list(dict.fromkeys(list(BOLUM_HEDEF.values()) + ["## ARSIV DIZINI"]))


def cmd_bolum_kur(a):
    """Eksik ZORUNLU bolumleri canliya ekler — `derle`nin (`BOLUM_HEDEF`) ve
    H6'nin (`## ARSIV DIZINI`) ihtiyac duyduklari basliklar. Var olan bolume
    DOKUNMAZ: icerigini tasimaz, siralamaz, yeniden yazmaz -- yalniz EKSIK
    olani, ilk `# ` basligindan SONRA, dosyanin USTUNE ekler (olculdu: elle
    bu konuma eklendiginde `derle` calisiyor). Idempotent: ikinci kosumda
    `0 bolum eklendi` der, hicbir bayt degismez."""
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    L = satirlar(y.canli)
    eksik = [b for b in _BOLUM_KUR_ADAYLARI if _bolum_araligi(L, b)[0] is None]
    if not eksik:
        print("0 bolum eklendi (zorunlu bolumlerin hepsi zaten var).")
        return 0
    if a.dene:
        print("KURU KOSUM (--dene) — %d bolum EKLENECEK, hicbir sey YAZILMADI:" % len(eksik))
        for b in eksik:
            print("  + %s" % b)
        return 0
    kilit_al(y)               # tek yazar: es zamanli yazma KAYIP GUNCELLEME uretir
    # Yer: ilk '# ' basligindan SONRA, dosyanin USTUNE (olculdu: derle'nin
    # calismasi icin yeterli ve tek konum; SONA eklemek de calisirdi ama
    # kullanicinin gozden kacirma riskini artirirdi).
    i0 = 1 if (L and L[0].startswith("# ")) else 0
    ek = []
    for b in eksik:
        ek += ["", b, ""]
    L = L[:i0] + ek + L[i0:]
    yaz(y.canli, "\n".join(L))
    print("%d bolum EKLENDI:" % len(eksik))
    for b in eksik:
        print("  + %s" % b)
    zincir_halka(y, "BOLUM_KUR", "eksik zorunlu bolum kuruldu: %s" % ", ".join(eksik))
    print("\n  Sonraki: python hafiza.py derle --kok=\"%s\"" % kok)
    return 0

# ---------------------------------------------------------------- korunan

def korunan_blok_bul(metin, bas, son):
    """KORUNAN blogun KANONIK kapsami. Tek ev: `korunan` ve H8 AYNI fonksiyonu
    cagirir — iki ayri regex iki ayri sinir demektir ve o ayrisma B4-6'nin ta
    kendisiydi.

    B4-6 (Fable 4. tur, ORTA): kapsam `re.escape(bas) + ".*?" + re.escape(son)`
    idi — CIMRI eslesme korumayi `son`un ILK karakterinde bitiriyordu. Ayni
    satirin devamini, yani kuralin GOVDESINI degistirmek kapiyi YESIL birakiyordu
    (olculdu: "BUDAMA TESTI: KURAL IPTAL EDILDI" dosyada dururken exit 0).
    Kapi kor DEGILDI; SINIRI yanlisti. Kapsam artik `son`un bulundugu satirin
    SONUNA kadar uzanir."""
    return re.search(re.escape(bas) + r".*?" + re.escape(son) + r"[^\n]*", metin, re.S)


def korunan_blok_bul_eski(metin, bas, son):
    """v2.4.1 kapsami — YALNIZCA gecis teshisi icin (bkz. H8). Yeni beyan URETMEZ."""
    return re.search(re.escape(bas) + r".*?" + re.escape(son), metin, re.S)


def cmd_korunan(a):
    """H8: bir dosyadaki isaretli blogu KORUNAN ilan eder (hash'lenir). Kapsam:
    korunan_blok_bul (B4-6 — `son` isaretinin SATIR KUYRUGU dahil).
    Blok bilincli degistiginde kapi KIRMIZI yanar — dogrusu budur: 'beyan et ya da kir'."""
    kok = kok_bul(a.kok); rc = rc_oku(kok); y = Y(kok, rc)
    zincir_on_kontrol(y, rc)  # yarim is birakma: bozuk zincirde ISE BASLAMA
    kilit_al(y)               # tek yazar: es zamanli derle KAYIP GUNCELLEME uretiyordu
    if not a.gerekce or len(a.gerekce.strip()) < 15:
        oldur("GEREKCESIZ KORUMA YASAK (en az 15 karakter).")
    # FABLE 3. TUR · B-3: B-2'nin OKUMA kardesi — --dosya da denetimsizdi;
    # proje disindaki bir dosya okunup dis yol _KORUNAN.json'a isleniyordu.
    p = cli_yol_coz(kok, a.dosya, "--dosya")
    if not os.path.isfile(p):
        oldur("dosya yok: " + a.dosya)
    dosya_ad = kok_goreli(kok, p)      # O-5: deftere KANONIK goreli yol yazilir
    _t = oku(p)
    if _t.count(a.bas) != 1 or _t.count(a.son) != 1:
        oldur("KORUNAN isaret cifti %s'te %d/%d kez geciyor (1/1 olmali).\n"
              "  Benzersiz olmayan isaretle koruma OLCULEMEZ: sahte bir kopya tahrifi gizler.\n"
              "  Daha benzersiz bir isaret sec (ornek: <!--KORU:PROTOKOL-BAS-->)."
              % (a.dosya, _t.count(a.bas), _t.count(a.son)))
    m = korunan_blok_bul(_t, a.bas, a.son)
    if not m:
        oldur("blok bulunamadi: [%s .. %s]" % (a.bas, a.son))
    d = defter_liste(y.korunan, "bloklar", {"dosya": str, "bas": str, "son": str, "sha": str})
    d["bloklar"] = [b for b in d["bloklar"]
                    if not (kok_goreli(kok, os.path.join(kok, b["dosya"])) == dosya_ad
                            and b["bas"] == a.bas and b["son"] == a.son)]
    d["bloklar"].append({"dosya": dosya_ad, "bas": a.bas, "son": a.son,
                         "sha": sha(m.group(0)), "gerekce": a.gerekce.strip(),
                         "tarih": bugun()})
    yaz(y.korunan, json.dumps(d, ensure_ascii=False, indent=1) + "\n")
    zincir_halka(y, "KORUNAN", a.gerekce.strip(), ek={"dosya": dosya_ad})
    # B4-6: korunan ARALIK da basilir. Denetci "neyin korundugunu" ciktidan
    # okuyamiyordu; kapsam sessiz kaldigi surece sinir hatasi gorunmez kalir.
    _g = m.group(0)
    print("KORUNDU: %s [%s .. %s] sha %s..." % (dosya_ad, a.bas[:20], a.son[:20], sha(_g)[:16]))
    print("  kapsam: %d bayt · %d satir · son satir kuyrugu: %s"
          % (len(_g.encode("utf-8")), _g.count("\n") + 1,
             repr(_g.split("\n")[-1][len(a.son.split("\n")[-1]):]) if a.son in _g else "?"))

# ---------------------------------------------------------------- KAPI

def cmd_surum(a):
    """SURUM sabiti + motorun KENDI SHA256'si (KALEM 4, 6 Eyl 2026).

    `SKILL.md` §8 sunu yaziyordu: "Surum, satir sayisi ve SHA buraya YAZILMAZ —
    bayatlar... Kendin olc: sha256sum hafiza.py · surum icin dosyanin basindaki
    SURUM sabiti. (Motorun surumunu soran bir bayrak henuz yok — bu bir eksiktir,
    olculdu.)" Bu komut o eksigi kapatir: belge SAYIYI TASIMAZ, arac KENDINI OLCER.

    SHA `__file__`den hesaplanir, kaynak agacindan DEGIL: bir kopyadan (ornegin
    mutantin kum havuzundan) kosuluyorsa O KOPYANIN SHA'sini basar. Dogru olan
    budur — kullanicinin elindeki dosya hangisiyse hukum onun hakkindadir.

    Kok GEREKTIRMEZ: proje disinda da kosar."""
    print("hafiza.py %s" % SURUM)
    print("sha256    %s" % sha_dosya(os.path.abspath(__file__)).upper())
    return 0


HOOK_ADI = "pre-commit"

HOOK_GOVDESI = """#!/bin/sh
# hafiza-kur %s — `hafiza.py hook --kur` tarafindan yazildi.
# Davranis, skill/references/sablonlar.md'deki sablonla AYNIDIR.
PY="${HAFIZA_PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
fi
"$PY" "%s" kapi --kok="$(git rev-parse --show-toplevel)" || {
  echo "HAFIZA KAPISI KIRMIZI — commit durduruldu."
  exit 1
}
"""


def _git_hooks_dizini(kok):
    """hooks dizinini GIT'IN KENDISINE sordurur: `git rev-parse --git-path hooks`.

    `.git`i elle DIZIN sanmak, 4 Eyl 2026'da ISIRAN gitfile korlugunun ta
    kendisiydi: worktree / `--separate-git-dir` / submodule calisma agacinda
    `.git` bir METIN DOSYASIDIR. Ayrica `core.hooksPath` ayari yalniz bu yolla
    dogru cozulur — elle `.git/hooks` kuran bir arac, o ayari kullanan projede
    hook'u HIC CALISMAYAN bir yere yazar ve bunu FARK ETMEZ."""
    if not shutil.which("git"):
        return None
    r = subprocess.run(["git", "-C", kok, "rev-parse", "--git-path", "hooks"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        return None
    yol = (r.stdout or "").strip()
    if not yol:
        return None
    return yol if os.path.isabs(yol) else os.path.join(kok, yol)


def cmd_hook(a):
    """`.git/hooks/pre-commit` yazar — kapi kirmiziysa commit DURUR (KALEM 5).

    NEDEN VAR: `SKILL.md` §1 tablosu KAPILI kademe icin "Otomatik kapi + git hook"
    diyordu ve §9 "Git hook bunu kismen zorlar" diye ekliyordu; ama motorda hook
    ureten HICBIR kod yoktu (olculdu: `grep -c hook hafiza.py` = 0). `sablonlar.md`
    elle kurulacak bir sablon veriyordu. Yani BELGE bir otomatiklestirme vaat
    ediyor, KOD vermiyordu — belge-kod celiskisi, bu deponun kendi kapaginda
    bir kez daha.

    VAR OLAN HOOK UZERINE YAZILMAZ: baskasinin hook'unu sessizce ezmek, aracin
    "hicbir satir silinmez, tasinir" ilkesiyle carpisir. Durur, icerigin ilk
    satirlarini gosterir ve `--zorla` ister."""
    kok = kok_bul(a.kok)
    if not _git_kokte_mi(kok):
        oldur("git deposu yok (ya da `%s` bir calisma agacinin KOKU degil).\n"
              "  hook yalniz git deposunda kurulur." % kok)
    hd = _git_hooks_dizini(kok)
    if not hd:
        oldur("hooks dizini COZULEMEDI (`git rev-parse --git-path hooks` basarisiz).\n"
              "  git kurulu mu, depo saglam mi?")
    hedef = os.path.join(hd, HOOK_ADI)
    motor = os.path.abspath(__file__)
    # `_rel` TEK YERDIR (D-1 karari orada yasar); ciplak goreli-yol cagrisi
    # `faz0/yol_ayraci_kapisi.py` KAPI-1'i kirmizi yakar — olculdu (CI #96, uc
    # platform). Kok DISINDAysa mutlak yol yazilir: hook, kokten cikan bir yolu
    # `git rev-parse --show-toplevel` ile birlestiremez.
    # NOT: o kapinin deseni YORUM ile KODU ayirt etmiyor; bu satirlarda cagrinin
    # tam yazimi bilerek KULLANILMADI (bkz. DURUM.md "bilinen sinirlar").
    rel = _rel(motor, kok)
    yol = motor if rel.startswith("..") else rel
    if os.path.exists(hedef) and not getattr(a, "zorla", False):
        try:
            bas = "".join(open(hedef, encoding="utf-8", errors="replace").readlines()[:3])
        except OSError:
            bas = "(okunamadi)"
        oldur("hook ZATEN VAR: %s\n  ilk satirlari:\n%s\n"
              "  Uzerine YAZILMADI. Bilerek degistirmek istiyorsan: --zorla"
              % (hedef, "".join("    " + x for x in bas.splitlines(True))))
    try:
        os.makedirs(hd, exist_ok=True)
        with open(hedef, "w", encoding="utf-8", newline="\n") as f:
            f.write(HOOK_GOVDESI % (SURUM, yol))
        os.chmod(hedef, 0o755)
    except OSError as ex:
        oldur("hook yazilamadi: %s" % ex)
    print("HOOK KURULDU: %s" % hedef)
    print("  motor      : %s" % yol)
    print("  davranis   : `kapi` KIRMIZI ise commit DURUR (exit 1)")
    print("  gecici pas : git commit --no-verify   (kacis yolu; hook kaldirilmaz)")
    return 0


def cmd_kapi(a):
    """BAGIMSIZ DENETIM (ORTA-YUKSEK): rapor SONDA basildigi icin, olcumun herhangi
    bir yerindeki tek bir SystemExit (ornegin bozuk baytli TEK bir arsiv dosyasi)
    BUTUN kapilarin ciktisini yutuyordu — kullanici hangi kapinin yesil oldugunu
    goremiyordu. Artik govde ayri; ne olursa olsun O ANA KADAR TOPLANAN hukum basilir."""
    F, N, O = [], [], []          # FAIL, NOT, OLCEMIYORUM
    kesildi = None
    _KAPI_KOK[0] = ""
    try:
        _kapi_govde(a, F, N, O)
    except SystemExit as e:
        if isinstance(e.code, int) and e.code == 0:
            raise
        kesildi = _ilk_satir_isaretli(SON_HATA[0] or "olcum durdu")
        F.append("[KAPI] OLCUM YARIDA KESILDI: %s" % kesildi)
        F.append("      -> Bundan SONRAKI kapilar KOSULMADI; hukumleri 'OLCULMEDI'dir.")
    print("=== HAFIZA KAPISI v%s === kok: %s" % (SURUM, _KAPI_KOK[0] or "?"))
    for n in N:
        print("  · " + n)
    for o in O:
        print("  ? " + o)
    if F:
        # Y2 (Onur kilidi 4 Eki 2026): ILK `[` basligindan ONCE dizilen 6-bosluklu detay satirlarinin
        # BASLIGI yok (fail() basligi olmedi/sayim tutarsiz): bulgu SAYILMAZ ama sessiz de KALMAZ.
        # Bilinen sinir: baska bir basligin ALTINA dusen yetim ayirt EDILEMEZ (yalniz "ilk basliktan
        # once" olculur). Etiketsiz YOKSA SONUC satiri BIREBIR eskisi.
        _ilk = (list(map(lambda x: x.startswith("["), F)) + [True]).index(True)
        _ey = len(list(filter(lambda x: x.startswith("      "), F[:_ilk])))
        _n = len([x for x in F if x.startswith("[")])
        if _ey:
            print("\nSONUC: FAIL (%d bulgu + %d ETIKETSIZ detay — sayim tutarsiz, motor kusuru)"
                  % (_n, _ey))
            print("  [?] ETIKETSIZ DETAY: ilk bulgu basligindan ONCE %d detay satiri var — hicbir "
                  "basliga baglanamadi:" % _ey)
        else:
            print("\nSONUC: FAIL (%d bulgu)" % _n)
        for f in F:
            print("  " + f)
        # A-2 (PAKETLEME SONRASI IC DENETIM, v2.4.1): "olcum YARIDA KESILDI" bir
        # KAPI HUKMU DEGILDIR — kapilarin bir kismi HIC KOSMADI. Buna ragmen
        # exit 1 donuyordu, yani gercek bir kirmiziyla AYNI kod. `kapi || dur`
        # diyen bir sarmalayici "olcemedim"i "kirmizi" saniyordu; belgede ise
        # "3 = olcum yapilamadi" YAZIYORDU. Soz koda uydurulmadi, KOD SOZE
        # UYDURULDU (Onur'un karari).
        #   Gercek bir kapi bulgusu VARSA 1 doner: olculmus bir kirmizi,
        #   eksik kapsamdan daha acildir ve sarmalayici onu gormek zorundadir.
        #   Bulgunun TAMAMI kesilmeden ibaretse 3 doner: hukum YOK.
        if kesildi and not [x for x in F if x.startswith("[") and not x.startswith("[KAPI]")]:
            print("  -> HUKUM YOK: olcum tamamlanamadi (cikis kodu 3).")
            return 3
        return 1
    if O:
        print("\nSONUC: YESIL (SINIRLI) — olculen her sey gecti, ama %d SEY OLCULMEDI "
              "(yukarida '?' ile isaretli). Kapsam TAM DEGILDIR." % len(O))
        # KALEM 3 (6 Eyl 2026): `YESIL (SINIRLI)` cikis kodu 0 veriyordu ve bu
        # BILINCLIYDI — beyanli gevseklik kapiyi kirmizi yakmaz. Ama sonucu
        # olculdu: `kapi && dagit` yazan bir CI, git'i olmayan / commit'siz /
        # `politika_gerekce` ile gevsetilmis bir projede DAGITIM YAPAR. Kapiyi
        # katilastirmak yanlis cevapti (kacis yolu olmayan kapi kirilan kapidir);
        # dogru cevap KAPSAMI CI'da ZORLANABILIR kilmaktir. Varsayilan davranis
        # BIREBIR korunur: bayrak verilmedikce yine 0 doner.
        if getattr(a, "kapsam_zorla", False):
            print("  -> --kapsam-zorla: KAPSAM EKSIK. Hukum YESIL ama TAM DEGIL; "
                  "cikis kodu 5.")
            return 5
    else:
        print("\nSONUC: YESIL — olculen her sey gecti.")
    return 0

_KAPI_KOK = [""]

# Y1 (Onur kilidi 4 Eki 2026): `_kapi_govde`nin iki erken donusu (H6 `HAFIZA DIZINI YOK`, H-
# `CANLI HAFIZA YOK`) "hicbir kapi kosmadi" demektir; hukum, o `fail()` satiri (kusurla/sabotajla)
# olmese bile duz YESIL kalamaz — `O.append` AYRI tanik, fail() metnini TEKRARLAMAZ (ayni parca
# olursa sabotaj olcumu orter). Gercek motorda fail de yanar: FAIL, exit 1 (degismez). Gerekce
# burada (govdenin disinda): `_kapi_govde` 80 satir tavaninda, ek satir `ihlal`i 9'dan oynatir.
# K-SATIR (5 Eki 2026): H18 cagrisi icin govdeye TEK satir girdi; yerini, govdenin SON satiri olan
# bos `return` (yorumsuz, deger tasimayan, davranisi OLMAYAN) ve onun bos satiri acti -> govde 80 -> 79
# satir, tavan ve `ihlal` 9 DEGISMEDI. Tavan YUKSELTILMEDI.
def _kapi_govde(a, F, N, O):
    kok = kok_bul(a.kok); _KAPI_KOK[0] = kok
    rc = rc_oku(kok); y = Y(kok, rc)
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    siki = bool(a.siki)
    # H16 (Onur kilidi 17 Agu 2026, YAPI_KAPISI_TASARIM.md §4.4): y.h ARTIK burada
    # DIZIN olarak sinanmiyor. Eskiden `dizinler=(y.h,)` idi ve y.h "dizin degil"
    # ya da "kacis" oldugunda bu cagri `oldur()` cagirip SystemExit(2) atiyordu ->
    # cmd_kapi yakalayip exit 3 ("OLCUM YARIDA KESILDI") basiyordu -> H16 DAHIL
    # HICBIR kapi kosmuyordu. Sozlesme degisti: y.h "dizin degil"/"kacis" artik
    # _kapi_h16'nin OLCTUGU, fail() ile RAPORLADIGI bir bulgu (exit 1) — kesilme
    # (exit 3) degil. `dosyalar=` kolu (H-LINK) DEGISMEDI, bu turun disinda.
    _cokad = yol_on_kontrol(y, dizinler=(), dosyalar=_korunacak_dosyalar(y, rc),
                            sessiz=True)
    if _cokad:
        fail("H-LINK", "%d dosyanin proje DISINDA da bir adi var (hardlink) — bu dosyalara "
                       "yazmak oradaki adi da degistirir; denetim izi disari sizabilir:" % len(_cokad))
        for _p0 in _cokad[:5]:
            F.append("      - " + _rel(_p0, kok))
        F.append("      -> Yedek amacliysa: 'cp -al' yerine 'cp -a' kullan (bagimsiz kopya).")
    if not os.path.isdir(y.h):
        # KALEM C (Onur kilidi 18 Agu 2026, H16-DUZELTME-BRIEF.md §3): "YOK"/
        # "DIZIN DEGIL" ayrimi + TEK `fail()` cagrisi gerekcesi icin bkz.
        # `_kapi_h16`nin docstring'i (asagida) — [H6] etiketi burada KALIR.
        fail("H6", ("HAFIZA DIZINI DIZIN DEGIL: %s — bir dosya, "
                    "kirik link ya da link dongusu kaplamis olabilir. Tasi ya "
                    "da sil." % y.h)
                   if os.path.lexists(y.h) else
                   "HAFIZA DIZINI YOK: %s — arsiv tabani kayip." % y.h)
        O.append("KAPILAR KOSMADI: arsiv dizini cozulemedi (erken donus) — sonraki tum kapilar OLCULMEDI")
        return
    _kapi_h16(F, N, O, y)

    if not os.path.isfile(y.canli):
        fail("H-", "CANLI HAFIZA YOK: %s — hicbir kapi olculemez." % y.canli)
        O.append("KAPILAR KOSMADI: canli hafiza dosyasi cozulemedi (erken donus) — sonraki tum kapilar OLCULMEDI")
        return

    # ---- KAPILAR -------------------------------------------------------
    # Her kapi AYRI bir fonksiyondur; sira BURADA gorunur ve dosyadaki tanim
    # sirasiyla aynidir — H15'in H14'ten ONCE kosmasi dahil (cikti sirasi
    # sozlesmedir).
    #
    # 🔴 F/N/O NEDEN DISARIDAN VERILIR (kapilar neden "saf" DEGIL):
    # Ilk tasarim her kapinin kendi (bulgular, notlar, olculemedi) uclusunu
    # DONDURMESIYDI. OLCULDU (11 Agu 2026) ve GERI ALINDI: o bicimde bir kapi
    # yarida SystemExit atarsa (or. H0 once CIPA BOZULDU yazar, sonra ayni
    # kapida _ZINCIR.jsonl gecersiz UTF-8 cikip oldur() calisir) kapinin O ANA
    # KADAR TOPLADIGI bulgu yerel listede kalir ve KAYBOLUR.
    #     bolme oncesi : FAIL (2 bulgu) · [H0] CIPA BOZULDU var · exit 1
    #     saf bicimde  : FAIL (1 bulgu) · [H0] KAYIP             · exit 3
    # Yani OLCULMUS BIR KIRMIZI, "hukum yok"a donusuyordu. cmd_kapi'nin kendi
    # sozlesmesi bunun tersini garanti eder: "ne olursa olsun O ANA KADAR
    # TOPLANAN hukum basilir". Saflik bir tercih, o garanti bir KORUMADIR ve
    # korumalar kanitsiz sokulmez. Kapilar toplayiciya DOGRUDAN yazar; boylece
    # bolme oncesiyle ayni liste nesnesi, ayni anda dolar.
    #
    # Uc kapi bir sonrakine veri tasir ve bu bagimlilik IMZADA gizlenemez:
    #     bl  H10 -> H12        ks  H11 -> H12        t_son  H12 -> H14
    # Tuketici yeniden HESAPLAMAZ: canli_bloklar()/adr_listesi() ikinci kez
    # tam tarama demektir ve B-6 (300k satirda kapi < 8 sn) zaten sinirdadir.
    _kapi_h0(F, N, O, y)
    _kapi_h1(F, N, O, kok, rc, y, siki)
    _kapi_h2(F, N, O, rc, y)
    _kapi_h3(F, N, O, rc, y)
    _kapi_h4(F, N, O, kok, y)
    _kapi_h5(F, N, O, rc, y)
    _kapi_h6(F, N, O, y)
    _kapi_h7(F, N, O, rc, y)
    _kapi_h8(F, N, O, kok, y)
    _kapi_h9(F, N, O, kok, y)
    bl = _kapi_h10(F, N, O, y)
    ks = _kapi_h11(F, N, O, y)
    t_son = _kapi_h12(F, N, O, rc, y, bl, ks)
    _kapi_h13(F, N, O, kok, rc, y)
    _kapi_h15(F, N, O, rc, y)
    _kapi_h14(F, N, O, kok, rc, y, t_son)
    _kapi_h17(F, N, O, y)
    _kapi_uyarilar(N, kok, y)


# --------------------------------------------------------- KAPI GOVDELERI
# FAZ C: her kapi AYRI bir fonksiyondur — girdisi imzasinda gorunur, hukmunu
# imzada verilen toplayiciya (F/N/O) yazar. Hicbiri YAZDIRMAZ (print yok).
# Toplayicinin neden DONUS DEGERI degil de PARAMETRE oldugu _kapi_govde'deki
# KAPILAR blogunda olculmus gerekcesiyle yazilidir: saf donus bicimi, kapi
# yarida kesilirse o ana kadarki bulguyu KAYBEDIYORDU.
#
# NEDEN BURADA (dosyanin sonunda, _kapi_govde'den SONRA): faz0/sabotaj.py her
# hukum cagrisini (lineno, col) sirasina gore numaralandirir ve kapsam
# envanteri o numaralara baglidir. Bu fonksiyonlar _kapi_govde'den ONCE
# tanimlanirsa numaralandirma 3 kayar ve envanter karsilastirilamaz hale gelir.
#
# `fail` ADI DEGISTIRILEMEZ: sabotaj.py cagrilari AST'te Name.id == "fail"
# diye arar. Ad degisirse hicbir hedef bulunmaz ve kapsam envanteri sessizce
# 0'a duser — yani olcum kaybolur, kirmizi gorunmez.
#
# AYRICA: bu blokta ve asagidaki govdelerde, hukum cagrisinin metnini ACIK
# YAZMAKTAN kacinilir. Olculdu (11 Agu 2026): esdegerlik olcutlerinden biri
# duz bir metin aramasidir (grep -c) ve bir YORUM satiri bile onu kaydirir —
# ilk uretimde sayi 61 yerine 63 cikti. Olcut kirilgandir; asil degismez olan
# sabotaj.py'nin AST sayimidir, ama kirilgan olcutu kendi prozanla bozma.


def _kapi_h0(F, N, O, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H0 CIPA -------------------------------------------------------
    if not os.path.isfile(y.snap) or not os.path.isfile(y.cipa):
        fail("H0", "_KAYNAK.md / _CIPA.json yok — kanit tabani kayip")
    else:
        c = defter_yukle(y.cipa, {})
        s = sha_dosya(y.snap)
        if s != c.get("sha"):
            fail("H0", "CIPA BOZULDU: _KAYNAK.md SHA %s… != _CIPA.json %s…"
                 % (s[:16], str(c.get("sha"))[:16]))
            F.append("      -> Snapshot KANIT TABANIDIR; degisirse H1 olcumu ANLAMSIZDIR.")
        # B4-11 (Fable 4. tur): zincir_dogrula IKI KEZ cagriliyordu; ikisi de tum
        # zinciri gezip TUM defter SHA'larini yeniden hesapliyordu (~%45 israf,
        # 4001 halkada 0.36 -> 0.24 sn). Zincir append-only ve sikistirmasiz
        # oldugu icin bu maliyet projenin omru boyunca DOGRUSAL buyur. Tek cagri.
        _zincir_hukumleri = zincir_dogrula(y)
        for h in _zincir_hukumleri:
            if h.startswith("~"):
                O.append("H0: " + h[1:])      # kanit YETERSIZ — hukum degil, isaret
            else:
                fail("H0", h)
        _zh = [x for x in _zincir_hukumleri if not x.startswith("~")]
        N.append("H0: cipa %s · zincir %s" % ("saglam" if s == c.get("sha") else "BOZUK",
                 "saglam" if not _zh else "KIRIK"))


# ------------------------------------------------ H1 ALT-BOLMESI (FAZ C)
# `_kapi_h1` (126 satir, CC 54) bes parcaya bolundu. Parcalar KAPININ KENDI
# YERINDE ve KOSUM SIRASINDA durur; ince `_kapi_h1` en sona konur.
#
# 🔴 SIRA NEDEN BOYLE: faz0/sabotaj.py her hukum cagrisini (lineno, col)
# sirasina gore numaralandirir ve 61 maddelik kapsam envanteri o numaralara
# baglidir. Parcalar baska bir sirayla yazilirsa numaralandirma kayar ve
# envanter karsilastirilamaz hale gelir — yani olcum kaybolur.
#
# 🔴 F/N/O NEDEN HALA PARAMETRE: 11 Agu 2026'da olculdu ve geri alindi —
# saf donus biciminde bir parca yarida SystemExit atarsa o ana kadar
# toplanan hukum yerel listede kalir ve KAYBOLUR. Koruma kanitsiz sokulmez.
#
# TEK ISTISNA `_h1_kova_bek`: o blokta HIC hukum cagrisi yoktur (olculdu:
# 0 adet), dolayisiyla kaybedilecek bulgu da yoktur. Saflik orada bir tercih
# degil, olcumle guvenli kilinmis bir sadelestirmedir.
#
# `fail` ADI DEGISTIRILEMEZ: sabotaj.py cagrilari AST'te Name.id == "fail"
# diye arar. Ad degisirse hicbir hedef bulunmaz ve kapsam envanteri sessizce
# 0'a duser.
#
# Parcalar arasi veri TAM DORT KENARDIR ve hepsi imzada gorunur:
#     bekle  BEYAN -> FARK        snapL, duz  BEYAN -> KOVA
#     var    GERCEK -> FARK       canliA      GERCEK -> KOVA


def _h1_beyan(F, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    snapL = satirlar(y.snap)
    if snapL and snapL[-1] == "":
        snapL.pop()
    bekle = cok_kume([norm(s) for s in _uretilen_haric(snapL) if anlamli(s)])
    snap0 = dict(bekle)
    duz = defter_liste(y.duzelt, "duzeltmeler", {"satir": (int, str), "eski": str, "yeni": str})["duzeltmeler"]
    for d in duz:
        e, n = norm(d["eski"]), norm(d["yeni"])
        if not ck_sil(bekle, e):
            fail("H1", "beyan edilen DUZELTME kaynagi snapshot'ta YOK (satir %s) — sahte duzeltme" % d["satir"])
        ck_ekle(bekle, n)
        if len(str(d.get("gerekce", ""))) < 10:
            fail("H1", "duzeltme %s GEREKCESIZ" % d["satir"])
    yeniler = []
    if os.path.isfile(y.yeni):
        yeniler = [norm(s) for s in satirlar(y.yeni) if s.strip() and not s.startswith(";;")]
    for s in yeniler:
        if s in snap0:
            fail("H1", "'YENI' diye beyan edilen satir snapshot'ta ZATEN VAR (kayip maskeleme suphesi): " + s[:70])
        ck_ekle(bekle, s)
    return snapL, bekle, duz


def _h1_gercek(F, O, kok, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    canliA = icerik_satirlari(y.canli)
    arsivP = arsiv_dosyalari(kok, y, rc)
    # Tek bozuk arsiv dosyasi H1'i dusurur ama DIGER kapilari dusurmemeli;
    # ustelik "hangi dosya" bilgisi kullaniciya lazim.
    arsivA, arsiv_okunamayan = [], []
    for p0 in arsivP:
        tamam, sat = kapi_yalit(O, "H1 (%s)" % _rel(p0, kok),
                                anlamli_satirlar, p0)
        if tamam:
            arsivA.extend(sat)
        else:
            arsiv_okunamayan.append(_rel(p0, kok))
    if arsiv_okunamayan:
        fail("H1", "%d arsiv dosyasi OKUNAMADI — bu dosyalardaki satirlar 'KAYIP' "
                   "gorunebilir; once dosyalari duzelt: %s"
             % (len(arsiv_okunamayan), ", ".join(arsiv_okunamayan[:3])))
    var = cok_kume(canliA + arsivA)
    return canliA, var


def _h1_fark(F, N, y, siki, bekle, var):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    eksik = ck_fark(bekle, var)
    fazla = ck_fark(var, bekle)
    if eksik:
        fail("H1", "%d satir KAYIP (snapshot'ta var, hicbir ciktida yok):" % len(eksik))
        for s in eksik[:5]:
            F.append("      - KAYIP: " + s[:100])
        if len(eksik) > 5:
            F.append("      … +%d satir daha" % (len(eksik) - 5))
    if fazla and siki:
        # IC DENETIM (B-4): `_canli_ekle_beyan` snapshot'ta ZATEN gecen satirlari
        # (kayip-maskeleme korumasi geregi) _YENI_SATIRLAR.txt'ye yazmaz; ama
        # `<!-- /blok -->` gibi YAPISAL satirlar her sablonda gectigi icin aracin
        # KENDI yazdigi her kapanis ebediyen "beyansiz" gorunuyordu. Sonuc: --siki
        # daha ILK `kur`dan itibaren kirmizi ve gercek bir enjeksiyon 58 sahte
        # pozitifin altinda KAYBOLUYORDU. Kova'ya BEYAN EDILMIS satirlar (ek_canli)
        # burada da dusulur — beyan beyandir, hangi deftere yazildigi onemli degil.
        _beyanli = cok_kume([norm(x) for x in
                             (defter_yukle(y.kova, {"satirlar": {}}).get("ek_canli") or [])])
        fazla = ck_fark(cok_kume(fazla), _beyanli)
    if fazla and siki:
        fail("H1", "%d satir BEYANSIZ EKLENMIS (--siki):" % len(fazla))
        for s in fazla[:5]:
            F.append("      - FAZLA: " + s[:100])
        if len(fazla) > 5:
            # "SESSIZ KIRPMA YOK" ilkesi: eksik listesinde vardi, fazla'da YOKTU.
            F.append("      … +%d satir daha" % (len(fazla) - 5))
    elif fazla:
        N.append("H1: +%d yeni satir (mesru buyume; KAYIP yok)" % len(fazla))



def _h1_kova_bek(kv, snapL, duz):
    L = list(snapL)
    for d in duz:
        i = tamsayi(d["satir"], "_DUZELTMELER.json > satir") - 1
        if 0 <= i < len(L) and norm(L[i]) == norm(d["eski"]):
            L[i] = norm(d["yeni"])
    uretilen = set(_ur.strip() for _ur in [V2BAS, V2SON])
    ic_uretilen, uretilen_idx = False, set()
    for _i, _s in enumerate(L):
        _d = _s.strip()
        if _d == V2BAS:
            ic_uretilen = True; uretilen_idx.add(_i); continue
        if _d == V2SON:
            ic_uretilen = False; uretilen_idx.add(_i); continue
        if ic_uretilen:
            uretilen_idx.add(_i)
    bek = list(kv.get("ek_canli", []))     # baseline-SONRASI beyan edilmis canli satirlar
    for i, k in kv["satirlar"].items():
        idx = tamsayi(i, "_KOVA.json > satirlar anahtari") - 1
        if idx in uretilen_idx:
            continue
        if 0 <= idx < len(L) and str(k).startswith("CANLI") and anlamli(L[idx]):
            bek.append(norm(L[idx]))
    return bek


def _h1_kova(F, y, snapL, duz, canliA):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # KOVA — yerlesim korlugu
    if not os.path.isfile(y.kova):
        fail("H1-KOVA", "_KOVA.json YOK — yerlesim olculemiyor")
    else:
        kv = defter_yukle(y.kova, {"satirlar": {}})
        if not isinstance(kv.get("satirlar"), dict):
            if "satirlar" in kv:
                defter_hata("_KOVA.json", "'satirlar' bir nesne olmali, %s bulundu."
                            % type(kv.get("satirlar")).__name__)
            kv["satirlar"] = {}
        metin_listesi(kv.get("ek_canli", []), "_KOVA.json", "ek_canli")
        bek = _h1_kova_bek(kv, snapL, duz)
        bekC = cok_kume(bek)
        tasKayit = jsonl_yukle(y.tasinma, ["satirlar"])
        for r in tasKayit:
            metin_listesi(r.get("satirlar"), "_TASINMA.jsonl", "satirlar")
            if "hedef" in r and not isinstance(r["hedef"], str):
                defter_hata("_TASINMA.jsonl", "'hedef' metin olmali, %s bulundu."
                            % type(r["hedef"]).__name__)
            for s in r.get("satirlar", []):
                ck_sil(bekC, norm(s))
        kacan = ck_fark(bekC, cok_kume(canliA))
        if kacan:
            fail("H1-KOVA", "%d satir CANLIDA OLMALIYDI, YOK — BEYANSIZ TASINMA:" % len(kacan))
            for s in kacan[:5]:
                F.append("      - CANLIDAN KACMIS: " + s[:100])
            F.append("      -> Tasimayi ARACLA yap: hafiza.py emekli <bas>-<son> --not \"...\"")
        for r in tasKayit:
            hp = os.path.join(y.h, r.get("hedef", ""))
            hMS = cok_kume(anlamli_satirlar(hp)) if os.path.isfile(hp) else {}
            yok = [s for s in r.get("satirlar", []) if norm(s) not in hMS]
            if yok:
                fail("H1-KOVA", "beyan edilen tasima HEDEFTE YOK (%s): %d satir — sahte beyan"
                     % (r.get("hedef"), len(yok)))


def _kapi_h1(F, N, O, kok, rc, y, siki):
    # ---- H1 BUTUNLUK + KOVA --------------------------------------------
    if not os.path.isfile(y.snap):
        return
    snapL, bekle, duz = _h1_beyan(F, y)
    canliA, var = _h1_gercek(F, O, kok, rc, y)
    _h1_fark(F, N, y, siki, bekle, var)
    _h1_kova(F, y, snapL, duz, canliA)


def _kapi_h2(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H2 SISME ------------------------------------------------------
    bayt = os.path.getsize(y.canli)
    tavan = rc["tavan_kb"] * 1024
    if bayt > tavan:
        fail("H2", "canli hafiza SISTI: %.1f KB > %d KB tavan — emekli et (hafiza.py emekli)"
             % (bayt / 1024.0, rc["tavan_kb"]))
    else:
        N.append("H2: %.1f / %d KB (%%%d dolu)" % (bayt / 1024.0, rc["tavan_kb"],
                                                   round(100.0 * bayt / tavan)))


def _kapi_h3(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H3 BOLUM ------------------------------------------------------
    basliklar = [s for s in satirlar(y.canli) if s.startswith("#")]
    for b in rc["zorunlu_bolumler"]:
        if not any(bas_eslesir(x, b) for x in basliklar):
            fail("H3", "zorunlu bolum YOK: " + b)


# ------------------------------------------------ H4 ALT-BOLMESI (FAZ C)
# `_kapi_h4` (61 satir, CC 32) DORT parcaya bolundu; ince `_kapi_h4` en sona konur.
# Kalip `_kapi_h14` turunun aynisidir ve gerekceleri de aynidir:
#
# 🔴 SIRA: faz0/sabotaj.py hukum cagrilarini (lineno, col) sirasina gore
# numaralandirir; parcalar kapinin kendi yerinde ve kosum sirasinda durur.
#
# 🔴 UC PARCA F/N/O ALMIYOR: hukum listelerini DONDUREN bir parca yarida
# SystemExit atarsa toplanan bulgu KAYBOLUR (11 Agu 2026 olcumu). Burada koruma
# sokulmuyor: tasinan uc bolgede hukum cagrisi sayisi OLCULDU ve SIFIR — uretec
# her kosumda yeniden olcer ve sifir degilse YAZMAZ. `_h4_hukum` F ve N ALIR.
#
# `fail` ADI DEGISTIRILEMEZ: sabotaj.py AST'te Name.id == "fail" arar.
#
# Parcalar arasi veri DORT KENARDIR ve hepsi imzada gorunur:
#     metin           EBEVEYN       -> ADAYLAR
#     aday            ADAYLAR       -> ebeveyn (eksik listesi ebeveynde uretilir)
#     eksik, havuz    EBEVEYN/HAVUZ -> SINIFLANDIRMA
#     olu, tasinmis   SINIFLANDIRMA -> HUKUM


def _h4_adaylar(metin):
    # Yalniz TAM backtick icerigi bir yol ise aday sayilir: `hafiza.py kapi` bir KOMUTTUR, yol degil.
    aday = set()
    for ic in re.findall(r"`([^`\n]+)`", metin):
        ic = ic.strip()
        # Fable Bulgu 4: regex ASCII'ydi -> `belgeler/musteri.md` gibi TURKCE adli olu
        # baglantilar SESSIZCE atlaniyordu. Uzanti siniri da 6'ydi -> .keystore/.properties kaciyordu.
        if " " in ic or not re.fullmatch(r"[\w./\\-]+\.[A-Za-z0-9]{1,10}", ic, re.UNICODE):
            continue
        # UZANTI BEYAZ LISTESI: `location.href`, `path.join`, `q.token` KOD IFADESIDIR, yol degil.
        # (Alt-dizge/uzanti sezgisi bunlari yol saniyordu — gercek bir hafiza dosyasinda olculdu.)
        if ic.rsplit(".", 1)[-1].lower() not in DOSYA_UZANTILARI:
            continue
        # Yer tutucular yol degildir: GOREV_..._vX.md, KANIT_vN.md, <dosya>.md, NNNN-....md
        if re.search(r"(?:^|[^A-Za-z])v[XN](?:[^0-9]|$)|[<>*]|NNNN|YYYY|AAAA", ic):
            continue
        aday.add(ic.replace("\\", "/"))
    for ic in re.findall(r"\]\(([^)\s]+\.[A-Za-z0-9]{1,10})\)", metin):
        if not ic.startswith(("http://", "https://", "mailto:", "#")):
            aday.add(ic)
    return aday


# KALEM 2 (Onur kilidi 6 Eyl 2026, IS_EMRI_DEVRAL.md): _h4_havuz'un o kosumda
# gercekten HARIC tuttugu dizin kumesi (sabit liste + git'in yoksaydiklari).
# _h4_havuz'un IMZASI (`(kok)`) ve tek cagri yeri (`havuz = _h4_havuz(kok)`)
# FAZ C bolme mutantlarinin (h4_bolme_mutanti.py, fazC_bolucu_h4.py) capasidir
# ve DEGISTIRILMEZ; bu yan-kanal _kapi_h4'un KALEM 2-EK'i olcmesini saglar
# (bkz. _KAPI_KOK icin ayni desen).
_H4_HARIC_SON = [set()]


def _h4_git_yoksayilanlar(kok):
    """git'in gorduğunu ELLE TAKLIT ETMEK yerine git'e SORDURULUR (KALEM 2).

    TEK COMMAND (toplu; dosya basina ayri surec YOK): `git ls-files --others
    --ignored --exclude-standard --directory` yoksayilan dizinleri TEK satirda
    (icine inmeden) ve yoksayilan KOK dosyalarini doner. `.gitignore` glob'u,
    `!` negasyonu, ic ice `.gitignore`'lar — hepsi GIT'IN KENDI mantigidir,
    burada ELLE ayristirilmaz.

    Git yoksa ya da sorgu basarisiz olursa BOS kume doner -> cagiran taraf
    (`_h4_havuz`) mevcut SABIT liste davranisina BIREBIR duser (b)."""
    if not _git_kokte_mi(kok):
        return set()
    try:
        r = subprocess.run(
            ["git", "-C", kok, "ls-files", "-z", "--others", "--ignored",
             "--exclude-standard", "--directory"],
            capture_output=True, timeout=120)
    except Exception:                                  # noqa: BLE001 — git YOK korunur
        return set()
    if r.returncode != 0:
        return set()
    yol = set()
    for oge in (r.stdout or b"").split(b"\0"):
        if not oge:
            continue
        yol.add(oge.decode("utf-8", "replace").rstrip("/"))
    return yol


# KALEM 1 (besli-paket/IS_EMRI_H4_YOKSAYILAN.md, 7 Eyl 2026, Onur kilidi
# "Bulgu olmaktan ciksin"): OLCULDU (Momentum kopyasi) — `main.dart.js` git'in
# YOKSAYDIGI (.gitignore) bir agacta 8 kopya halinde GERCEKTEN VARDI, ama
# `_h4_git_yoksayilanlar` (--directory ile DIZIN seviyesinde durur, ucuz) onu
# havuzdan cikardigi icin H4 "hicbir yerde yok" diyordu — olculmemis bir hukum
# (motor "git'in izledigi yerde yok"u olcuyor, "hicbir yerde yok" DIYOR).
# Bu yan-kanal, YALNIZ gercekten ihtiyac duyulunca (asagida `_kapi_h4`'ta hala
# 'olu' sayilan aday VARSA, ya da `_kapi_h9` bir soruya cevap ARIYORSA) TEK
# SEFERLIK, DOSYA seviyesinde (--directory YOK) tam yoksayilan dosya listesini
# ceker ve KALEM 1 (H4) ile KALEM 2 (H9) ARASINDA PAYLASILIR — aday/soru
# yoksa bu cagri HIC yapilmaz (maliyet sifir); ihtiyac varsa bu `kapi`
# kosumunda EN FAZLA BIR kez hesaplanir.
_H4_YOKSAYILAN_DOSYALAR = [None]


def _h4_git_yoksayilan_dosyalar(kok):
    """`_h4_git_yoksayilanlar`den AYRIDIR: o `--directory` ile yoksayilan
    DIZINLERI tek satirda dondurur (havuz insasi icin ucuz); bu fonksiyon
    `--directory` OLMADAN TAM DOSYA yollarini doner (300.000 dosyada 0,85 sn,
    tek subprocess — olculdu, onceki turda). Git yoksa/sorgu duserse BOS kume
    doner -> cagiran taraf (asagida) hicbir sey BULAMAZ, davranis BIREBIR
    eskisi gibi kalir."""
    if _H4_YOKSAYILAN_DOSYALAR[0] is not None:
        return _H4_YOKSAYILAN_DOSYALAR[0]
    sonuc = set()
    if _git_kokte_mi(kok):
        try:
            r = subprocess.run(
                ["git", "-C", kok, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
                capture_output=True, timeout=120)
        except Exception:                                  # noqa: BLE001 — git YOK korunur
            r = None
        if r is not None and r.returncode == 0:
            for oge in (r.stdout or b"").split(b"\0"):
                if oge:
                    sonuc.add(oge.decode("utf-8", "replace"))
    _H4_YOKSAYILAN_DOSYALAR[0] = sonuc
    return sonuc


def _h4_kural_kaynagi(kok, rel):
    """`_h4_git_yoksayilan_dosyalar` bir dosyanin yoksayildigini SOYLER ama
    HANGI `.gitignore` satirinin yakaladigini SOYLEMEZ — bunun icin (yalniz
    zaten YOKSAYILI dendigi dogrulanmis, en fazla ucuncul birkac dosya icin)
    TEK bir `git check-ignore -v` cagrisi yeter (H9'un `izlenmeli` kumesi
    sabit 3 dosyadir; bu maliyet KALEM 1'in toplu sorgusuyla KARISTIRILMAZ)."""
    try:
        r = subprocess.run(["git", "-C", kok, "check-ignore", "-v", rel],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    except Exception:                                       # noqa: BLE001 — git YOK korunur
        return "kural kaynagi OLCULEMEDI"
    if r.returncode != 0 or not (r.stdout or "").strip():
        return "kural kaynagi OLCULEMEDI"
    return (r.stdout.split("\t", 1)[0] or "").strip()


def _h4_havuz(kok):
    haric_sabit = {".git", "node_modules", "__pycache__", ".venv"}
    haric_git = _h4_git_yoksayilanlar(kok)
    _H4_HARIC_SON[0] = haric_sabit | haric_git
    havuz = {}
    for r0, d0, f0 in os.walk(kok):
        d0[:] = [d for d in d0 if d not in haric_sabit
                 and _rel(os.path.join(r0, d), kok) not in haric_git]
        for f in f0:
            # B2 (4 Eki 2026): `.gitkeep` git'in bos-dizin YER TUTUCUSUDUR, bir dosya ADI degil. Havuza girerse
            # `](yol/.gitkeep)` gibi GERCEKTEN olmayan bir hedef "ayni adla baska yerde var" diye TASINMIS sayilir
            # (FAIL -> YESIL; OLCULDU). Bu satir asagidaki `_rel_f` .. `havuz.setdefault` BLOGUNUN USTUNDEDIR
            # (h4_gitignore_mutanti o blogun bitisikligine capa atar).
            if f == ".gitkeep":
                continue
            # besli-paket KALEM B (6 Eyl 2026, Onur kilidi 20:30): KALEM 2
            # yalniz DIZIN ekseninde suzuyordu — `_h4_git_yoksayilanlar`in
            # dondurdugu bir DOSYA (izlenen bir dizinin icindeki tek bir
            # `.gitignore`'lu dosya, ornegin `notlar/rapor.log`) `d0` filtresine
            # hic UGRAMADIGI icin havuza girmeye DEVAM ediyordu — duzeltme bu
            # ekseni HIC ACMAMISTI (BIREBIR ayni "yol tutmuyor" hukmu). Simdi
            # dosya dongusu de ayni `haric_git` kumesine karsi suzulur. `_rel`
            # zaten '/' ayracli kanonik bicim uretir (satir ~677) ve
            # `git ls-files` de '/' basar — ELLE ayrac cevirisi YAPILMAZ.
            _rel_f = _rel(os.path.join(r0, f), kok)
            if _rel_f in haric_git:
                continue
            havuz.setdefault(f, []).append(_rel_f)
    return havuz


def _h4_siniflandir(eksik, havuz):
    # SESSIZ KIRPMA YOK: hepsi siniflandirilir; ekranda kirpilan sayi ACIKCA yazilir.
    # (Eski surum eksik[:20] ile ilk 20'ye bakiyordu ve alfabetik siralama yuzunden
    #  gercek bir olu baglantiyi KACIRDI — bizzat mutant turunda olculdu.)
    # Fable Bulgu 7: yalniz basename eslesmesi "tasinmis" saymak, README.md/config.json
    # gibi yaygin adlarda kapiyi silahsizlandiriyordu. Artik BAGLAM araniyor:
    # ya arsiv altinda, ya da beyan edilen yolun bir dizin bileseni tutuyor.
    olu, tasinmis = [], []
    for p0 in eksik:
        adaylar = havuz.get(os.path.basename(p0)) or []
        beyan_dizin = set(x for x in os.path.dirname(p0).split("/") if x)
        iyi = None
        for c0 in adaylar:
            c_dizin = set(x for x in os.path.dirname(c0).split("/") if x)
            if c_dizin & {"arsiv", "archive"} or (beyan_dizin and beyan_dizin & c_dizin):
                iyi = c0; break
        if iyi:
            tasinmis.append((p0, iyi, "TASINMIS"))
        else:
            # IS_EMRI_H4.md (Onur kilidi 6 Eylul 2026) KALEM (a): CIPLAK AD KOLU.
            # Canli hafiza dosyayi bazen SADECE ADIYLA anar, dizin BEYAN ETMEDEN
            # (ornek: "Dokuman: `QA_STRATEGI.md`"). Boyle bir beyan icin "yol
            # tutmuyor" hukmu VERILEMEZ — tutulacak bir yol hic BEYAN EDILMEMISTIR.
            # Agacta TAM BIR aday varsa dosya BULUNMUS sayilir. Fable Bulgu 7 (c)
            # burada da GECERLI: 0 ya da 2+ eslesme (asagidaki `len(adaylar) == 1`
            # sarti) ve dizinli-ama-baska-yerde beyanlar (`not beyan_dizin` sarti)
            # bu kola hic GIRMEZ, ikisi de OLU olarak KALIR.
            ciplak_tek = (not beyan_dizin and len(adaylar) == 1)
            if ciplak_tek:
                tasinmis.append((p0, adaylar[0], "CIPLAK_AD"))
            elif adaylar:
                olu.append((p0, "ayni adli baska dosya var ama yol tutmuyor: " + adaylar[0]))
            else:
                olu.append((p0, None))
    return olu, tasinmis


def _h4_yoksayili_kontrol(olu, kok):
    """KALEM 1 (besli-paket/IS_EMRI_H4_YOKSAYILAN.md, 7 Eyl 2026): `_h4_siniflandir`
    HALA DEGISTIRILMEDI (imzasi/govdesi FAZ C capasidir, KAPI-A..E onu BIREBIR
    sinar) — bu AYRI, IKINCI bir gecistir ve YALNIZ hala 'olu' sayilan adaylara,
    YALNIZ aday listesi BOS DEGILKEN uygulanir (maliyet sifir tipik durumda).

    KAPSAM BILEREK DAR: yalniz CIPLAK beyan (dizin bileseni YOK) — DIZIN
    BEYANLI vakalar (KAPI-A'nin `web/main.dart.js` ornegi gibi) bu kola
    BILEREK GIRMEZ, ZATEN 'git'in izledigi yerde yok' hukmunu KORUR (KALEM 2,
    IS_EMRI_DEVRAL.md); sadece ÇIPLAK ad (`main.dart.js` gibi hicbir dizin
    beyan etmeyen bir referans) olculmemis 'hicbir yerde yok' iddiasindan
    cikar.

    besli-paket/IS_EMRI_H4_COKLU_KOPYA.md (8 Eyl 2026, OLCULEN KOR KAPI):
    `_h4_siniflandir`in TRACKED-havuzdaki CIPLAK_AD kolu `len(adaylar)==1`
    sartini tasir (Fable Bulgu 7: "nereye tasindi?" sorusu 2+ eslesmede
    BELIRSIZDIR) — ama YOKSAYILAN havuzda soru FARKLIDIR: "bu ad diskte VAR
    mi?". Coklu eslesme burada belirsizlik DEGIL, DAHA GUCLU kanittir; ustelik
    build ciktilari DOGALARI GEREGI cok kopyalidir (Flutter hash'li build
    dizinleri, webpack/vite `dist`+`.cache`, .NET `bin`/`obj`) — AYNI sart
    burada kopyalaninca duzeltmenin hedefledigi vakalarin COGUNU disarida
    birakiyordu (Momentum'da OLCULDU: `main.dart.js` 8 kopya, `8 != 1` ->
    hala OLU). Simdi: 0 eslesme HALA disarida (OLU kalir), 1+ eslesme
    kabul edilir; 2+ ise mesaja '(+N kopya daha)' EKLENIR — kanit gizlenmez.

    DETERMINIZM (ayni is emri, KENDI tuzagi): `disk` bir `set`tir, `havuz_disk`
    listelerinin sirasi GARANTI DEGILDIR. Gosterilecek yol `sorted(adaylar)[0]`
    ile secilir — SIRALI, TEKRARLANABILIR. `adaylar[0]` (sirasiz) YAZILMAZ;
    ayni depoda ayni kosum FARKLI yol basmasi bu projede kabul edilemez."""
    disk = _h4_git_yoksayilan_dosyalar(kok)
    if not disk:
        return olu, []
    havuz_disk = {}
    for yol in disk:
        havuz_disk.setdefault(yol.rsplit("/", 1)[-1], []).append(yol)
    kalan_olu, yoksayili = [], []
    for p0, aciklama in olu:
        adaylar = havuz_disk.get(os.path.basename(p0)) or []
        if not os.path.dirname(p0) and adaylar:
            secili = sorted(adaylar)
            yer = (secili[0] if len(secili) == 1
                   else "%s (+%d kopya daha)" % (secili[0], len(secili) - 1))
            yoksayili.append((p0, yer, "CIPLAK_AD_YOKSAYILI"))
        else:
            kalan_olu.append((p0, aciklama))
    return kalan_olu, yoksayili


_H4_SOZ = {"CIPLAK_AD": "CIPLAK ADLA ANILDI (olu degil)",
           "CIPLAK_AD_YOKSAYILI": "CIPLAK ADLA ANILDI (git'te yoksayili, diskte VAR)"}


def _h4_hukum(F, N, olu, tasinmis):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    for p0, yer, tur in tasinmis[:5]:
        # IS_EMRI_H4.md KALEM (b): CIPLAK_AD, TASINMIS ile AYNI kelimeyle
        # RAPORLANMAZ — dosya taşınmadı, yalniz adiyla anildi (bkz. yukarida).
        # IS_EMRI_H4_YOKSAYILAN.md KALEM 1: CIPLAK_AD_YOKSAYILI de AYRI sozle
        # raporlanir — git'e yoksayili ama diskte VAR, bu da TASINMIS DEGILDIR.
        soz = _H4_SOZ.get(tur, "TASINMIS (olu degil)")
        N.append("H4: %s: '%s' -> %s" % (soz, p0, yer))
    if len(tasinmis) > 5:
        N.append("H4: … +%d tasinmis dosya daha (bulgu degil)" % (len(tasinmis) - 5))
    for p0, aciklama in olu[:10]:
        fail("H4", "OLU BAGLANTI: %s%s" % (p0, (" — " + aciklama) if aciklama else
                                           " (hicbir yerde yok)"))
    if len(olu) > 10:
        fail("H4", "… +%d OLU BAGLANTI daha (ekranda kirpildi, HEPSI sayildi)" % (len(olu) - 10))


def _kapi_h4(F, N, O, kok, y):
    # ---- H4 OLU BAGLANTI -----------------------------------------------
    metin = oku(y.canli)
    aday = _h4_adaylar(metin)
    eksik = [p for p in sorted(aday) if not os.path.exists(os.path.join(kok, p))]
    if eksik:
        # Tasinmis mi, yok mu? Ayni ADLA baska bir yerde duruyorsa bu OLU DEGIL, TASINMISTIR.
        havuz = _h4_havuz(kok)
        # KALEM 2-EK (Onur kilidi 6 Eyl 2026, IS_EMRI_DEVRAL.md): beyan edilen
        # yolun ILK BILESENI havuzdan HARIC tutulan bir dizinse (sabit liste +
        # git'e sorulan yoksayma) kapi ORAYA HIC BAKMADI -> "hicbir yerde yok"
        # HUKMU verilemez (olcume, olcemedigi bir yer icin hukum vermek dogru
        # degildir). Boyle bir yol F'ye degil O'ya gider.
        _haric = _H4_HARIC_SON[0]
        for _p in [p for p in eksik if p.split("/", 1)[0] in _haric]:
            O.append("H4: %s havuz disinda (yoksayilan dizin) — OLCULEMEDI" % _p)
        eksik = [p for p in eksik if p.split("/", 1)[0] not in _haric]
        olu, tasinmis = _h4_siniflandir(eksik, havuz)
        if olu:
            # KALEM 1 (besli-paket/IS_EMRI_H4_YOKSAYILAN.md): hala 'olu' sayilan
            # adaylara IKINCI bir sans — git'in yoksaydigi ama diskte GERCEKTEN
            # VAR olan bir dosya olabilirler (bkz. `_h4_yoksayili_kontrol`).
            olu, yoksayili = _h4_yoksayili_kontrol(olu, kok)
            tasinmis = tasinmis + yoksayili
        _h4_hukum(F, N, olu, tasinmis)


def _kapi_h5(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H5 SURUM TEKILLIGI --------------------------------------------
    ka = rc.get("kanonik_artefakt", "")
    if ka:
        try:
            re.compile(ka)
        except re.error as e:
            fail("H5", "kanonik_artefakt GECERSIZ regex (%s): %s" % (e, ka))
            ka = ""
    if ka:
        i, j = _bolum_araligi(satirlar(y.canli), "## KARAR GUNLUGU")
        L = satirlar(y.canli)
        disi = [(n + 1, s) for n, s in enumerate(L)
                if re.search(ka, s) and not (i is not None and i <= n < j)]
        adlar = set(m.group(0) for _, s in disi for m in re.finditer(ka, s))
        if len(adlar) > 1:
            fail("H5", "SURUM TEKILLIGI KIRIK — karar gunlugu disinda %d farkli artefakt: %s"
                 % (len(adlar), ", ".join(sorted(adlar))))
        elif not adlar:
            # BAGIMSIZ DENETIM 6. TUR: desen GLOB yazilirsa ('prototip_v*.html') gecerli
            # bir regex oldugu icin hata VERMEZ, hicbir seye uymaz ve H5 tek satir bile
            # basmadigi icin kapinin FIILEN KAPALI oldugu HICBIR YERDEN anlasilmazdi.
            # "Olctum ve gecti" ile "hicbir seye bakmadim" ayirt edilebilmeli.
            O.append("H5: kanonik_artefakt HICBIR SEYE UYMUYOR (%s) — surum tekilligi "
                     "FIILEN OLCULMUYOR. Glob mu yazdiniz? Bu alan REGEX'tir "
                     "(ornek: prototip_v[0-9.]+[.]html)." % ka)
        else:
            N.append("H5: %d artefakt esleşmesi · tek surum (%s)"
                     % (len(disi), list(adlar)[0][:40]))
    else:
        N.append("H5: kanonik_artefakt tanimsiz — uygulanmadi")


def _kapi_h6(F, N, O, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H6 DIZIN ------------------------------------------------------
    arsivD = sorted(f for f in os.listdir(y.h) if re.match(r"^HAFIZA_.*\.md$", f))
    L6 = satirlar(y.canli)
    i, j = _bolum_araligi(L6, "## ARSIV DIZINI")
    if i is None:
        # KALEM 2 (besli-paket/IS_EMRI_BOLUM_KUR.md, 13 Eyl 2026): motorun her
        # temiz teshisinde oldugu gibi, CIKIS YOLU ADIYLA gosterilir (elle
        # "basligi ekle" DEGIL — komut VAR artik).
        fail("H6", "ARSIV DIZINI bolumu yok — CIKIS YOLU: python hafiza.py "
                   "bolum-kur --kok=\"%s\"" % y.kok)
    else:
        try:
            b6 = next(k for k in range(i, j) if L6[k].strip() == V2BAS)
            e6 = next(k for k in range(b6, j) if L6[k].strip() == V2SON)
            blok = "\n".join(L6[b6:e6 + 1])
        except StopIteration:
            blok = "\n".join(L6[i:j])
        for f in arsivD:
            if f not in blok:
                fail("H6", "arsiv dosyasi DIZINDE YOK: " + f)
        for f in re.findall(r"HAFIZA_[A-Za-z0-9._+-]+\.md", blok):
            if f not in arsivD:
                fail("H6", "DIZINDE var ama diskte YOK: " + f)


def _kapi_h7(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H7 KURAL-YERLESIMI --------------------------------------------
    L = satirlar(y.canli)
    evler = []
    for b in rc["kural_evi_bolumleri"]:
        a1, a2 = _bolum_araligi(L, b)
        if a1 is not None:
            evler.append((a1, a2))
    # B-6: desenler BIR KEZ derlenir (satir basina degil) ve dongude yeniden kullanilir.
    _desenler = kural_desenleri(rc["kural_isaretleri"])
    for n, s in enumerate(L):
        if not anlamli(s) or s.lstrip().startswith("#"):
            continue          # BASLIK bir kural degildir ("## KIRMIZI ÇİZGİLER" kendini tetiklemesin)
        # TEK TANIM: emekli / derle / H7 ayni tarayiciyi kullanir. Ayrisirlarsa
        # "bir yerde korunan, baska yerde korunmayan kural" doguyor (denetimde olculdu).
        if kural_isareti_var(s, rc["kural_isaretleri"], _desenler):
            if not any(a1 <= n < a2 for a1, a2 in evler):
                fail("H7", "KALICI KURAL yanlis evde (satir %d) — rotasyona girer, gorunmez olur:\n"
                           "      %s" % (n + 1, s.strip()[:100]))


def _kapi_h8(F, N, O, kok, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H8 KORUNAN ----------------------------------------------------
    if os.path.isfile(y.korunan):
        kor = defter_liste(y.korunan, "bloklar", {"dosya": str, "bas": str, "son": str, "sha": str})["bloklar"]
        for b in kor:
            p = os.path.join(kok, b["dosya"])
            if not os.path.isfile(p):
                fail("H8", "KORUNAN dosya yok: " + b["dosya"]); continue
            tamam, t = kapi_yalit(O, "H8 (%s)" % b["dosya"], oku, p)
            if not tamam:
                fail("H8", "KORUNAN dosya OKUNAMADI: " + b["dosya"]); continue
            # BAGIMSIZ DENETIM 5. TUR (YUKSEK): olcum ILK eslesmeyi aliyordu. Korunan
            # blogu TAHRIF edip dosyanin BASINA bozulmamis bir KOPYA koymak H8'i
            # tamamen atlatiyordu (olculdu: tahrif edilmis kural dosyada dururken kapi
            # YESILDI). Kural evi dosyasi H1 kapsaminda olmadigi icin baska hicbir kapi
            # da gormuyordu. Isaret cifti BIR KEZ gecmelidir; birden coksa olcum BELIRSIZDIR.
            n_bas, n_son = t.count(b["bas"]), t.count(b["son"])
            if n_bas != 1 or n_son != 1:
                fail("H8", "KORUNAN isaret cifti %s'te %d/%d KEZ geciyor (1/1 olmali) — "
                           "olcum BELIRSIZ; sahte kopya ile blok tahrifi gizlenebilir."
                     % (b["dosya"], n_bas, n_son))
                continue
            m = korunan_blok_bul(t, b["bas"], b["son"])
            if not m:
                fail("H8", "KORUNAN blok bulunamadi: %s [%s..%s]" % (b["dosya"], b["bas"][:24], b["son"][:24]))
            elif sha(m.group(0)) != b["sha"]:
                # B4-6 GECIS HUKMU: v2.4.1 kapsami `son`un satir kuyrugunu HIC
                # olcmuyordu. Kuyruk disarida birakilinca sha tutuyorsa, dosya
                # tahrif edilmis OLABILIR de OLMAYABILIR de — eski beyanda o
                # baytlarin kaydi YOK. "DEGISMIS (beyansiz)" demek ASILSIZ TAHRIF
                # SUCLAMASI olurdu (B-5 senaryosunun yasakladigi sey); "gecti"
                # demek ise kuyruk deligini acik birakirdi. Ucuncu hukum: OLCULEMEZ.
                _me = korunan_blok_bul_eski(t, b["bas"], b["son"])
                if _me is not None and sha(_me.group(0)) == b["sha"]:
                    _kuyruk = m.group(0)[len(_me.group(0)):]
                    fail("H8", "KORUNAN blok KAPSAMI GENISLEDI (B4-6): %s — beyan "
                               "v2.4.1 kapsamiyla yapilmis ve '%s' isaretinin SATIR "
                               "KUYRUGUNU hic olcmuyordu. Bugunku kuyruk: %s\n"
                               "      Bu kuyrugun beyandan bu yana degisip degismedigi "
                               "OLCULEMEZ (eski beyanda kaydi yok). GOZLE dogrula, "
                               "sonra yeniden beyan et: hafiza.py korunan --dosya=%s"
                         % (b["dosya"], b["son"][:24], repr(_kuyruk), b["dosya"]))
                else:
                    fail("H8", "KORUNAN blok DEGISMIS (beyansiz): %s — bilincliyse: hafiza.py muhur" % b["dosya"])
        N.append("H8: %d korunan blok" % len(kor))


def _git_kokte_mi(kok):
    """`kok` KENDISI bir git calisma agacinin KOKU mu? (v2.5.0, 20 Agu 2026)

    Eski sinama `os.path.isdir(kok/".git")`ydi ve SEKLE bakiyordu. Modern git'te
    `.git` cogu zaman DIZIN degil, gitdir'e isaret eden bir METIN DOSYASIDIR:
    `git worktree add`, `git init --separate-git-dir`, ve HER submodule calisma
    dizini bu sekli kullanir. Ucunde de depo TAMAMEN SAGLIKLIDIR ama `isdir()`
    False doner -> motor "git YOK" der, izlenirlik zinciri HIC kosmaz.

    UC KADEME (sirasi sozlesmedir):
      1. git BINARY yoksa -> False. (Ayri eksen: `.git` VAR ama git calismiyor.)
      2. `kok/.git` VARSA (dizin YA DA dosya) -> True. Icerigi COP ise bile True
         doner; bu BILEREKTIR — asagidaki `git log`/`rev-parse` dalı o zaman
         "git deposu OKUNAMADI: invalid gitfile format" diye DOGRU TESHIS basar.
         "git YOK" demek YANLIS TESHIS olurdu (kapatilmis P-1'in kardesi).
      3. `.git` yoksa git'in KENDISINE sorulur ama YALNIZ `--show-toplevel`
         KOKE ESITSE kabul edilir. `--git-dir` UST DIZINLERE YURUR; onunla bir
         git deposunun ALT DIZININDEKI her proje aniden "git var" olur ve
         defterleri commit'siz oldugu icin [H9] KIRMIZI yanar. OLCULDU
         (20 Agu 2026): `--git-dir` 3 alt-dizin kolunun 2'sini exit 0'dan
         exit 1'e tasiyor; bu kademe tasimiyor.
      ARIZASIZ BOZULMA: 3. kademedeki yol esitligi bir platformda sessizce
      bozulursa sinama 2. kademeye duser (= saf `exists`) ve 12 kolun 11'i
      dogru kalir; worktree/submodule korlugu GERI DONMEZ."""
    if not shutil.which("git"):
        return False
    if os.path.exists(os.path.join(kok, ".git")):
        return True
    r = subprocess.run(["git", "-C", kok, "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return False
    tepe = (r.stdout or "").strip()
    if not tepe:
        return False
    _n = lambda p: os.path.normcase(os.path.realpath(p))
    return _n(tepe) == _n(kok)


def _ust_git_izi(kok):
    """`kok`ten yukari yuruyup ilk `.git` girdisini (dizin YA DA gitfile) bulur -> yol | None. `_git_hali` 'depo yok' demeden ONCE bakar:
    ustte `.git` VARKEN git 'not a git repository' diyorsa (bozuk HEAD, hayalet gitdir) depo YOK degil, git OKUYAMIYOR demektir."""
    d = os.path.abspath(kok)
    while True:
        p = os.path.join(d, ".git")
        if os.path.lexists(p):
            return p
        ust = os.path.dirname(d)
        if ust == d:
            return None
        d = ust


def _git_hali(kok):
    """H21 SESSIZLIK (besli-paket/IS_EMRI_H21_SESSIZLIK.md, 20 Eki 2026): `kok` git KOKU degilken NEDEN degil? -> (hal, ayrinti).
    BINARY_YOK (git calistirilamiyor) · KOK_DEGIL (ust depo var; ayrinti = ust deponun kokU) · DEPO_DEGIL (ne burasi ne ustu depo: git 'not a
    git repository' diyor VE yukarida hicbir `.git` girdisi yok) · OKUNAMADI (git sorusunu yanitlamadi: dubious ownership, bozuk/hayalet ust
    `.git` vb.; ayrinti = ilk satir) · TUTARSIZ (git kok esit diyor ama kok sinamasi False dedi: asla olmamali). git mesaji LC_ALL=C ile
    sorulur (yerellesmis mesaj sinifi saptirmasin). Yalniz H9/H21 METNINI belirler; hukum/exit buradan degismez."""
    if not shutil.which("git"):
        return "BINARY_YOK", ""
    ortam = dict(os.environ, LC_ALL="C", LANGUAGE="C")
    try:
        r = subprocess.run(["git", "-C", kok, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=ortam, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return "OKUNAMADI", "sorgu basarisiz (%s)" % type(e).__name__
    hata = (r.stderr or "").strip()
    if r.returncode != 0:
        iz = _ust_git_izi(kok)
        if "not a git repository" in hata.lower() and "dubious ownership" not in hata and iz is None:
            return "DEPO_DEGIL", ""
        ayr = _ilk_satir_isaretli(hata) or "git cikis %d" % r.returncode
        return "OKUNAMADI", ayr if iz is None else "%s (ust dizinde .git var: %s)" % (ayr, iz)
    tepe = (r.stdout or "").strip()
    n = lambda p: os.path.normcase(os.path.realpath(p))
    if not tepe or n(tepe) == n(kok):
        return "TUTARSIZ", ""
    return "KOK_DEGIL", tepe


_H9_SONEK = " — icerik-adresli tarih OLCULEMIYOR (sessiz PASS verilmedi)"


def _h9_git_yok_cumlesi(kok):
    """H9 `git kokte degil` dali: UC AYRI cumle (binary yok / depo yok / kok degil) + OKUNAMADI; hukum sinifi (O) ve exit DEGISMEZ.
    Eski tek cumle ('git YOK') depoyu ve alt dizini de 'git yok' diye YANLIS teshis ediyordu (P-1 sinifi)."""
    hal, ayr = _git_hali(kok)
    if hal == "DEPO_DEGIL":
        return "H9: bu dizin bir git deposu degil (ust dizinlerde de yok)" + _H9_SONEK
    if hal == "KOK_DEGIL":
        return "H9: git deposunun KOKU degil (ust depo: %s)%s" % (ayr, _H9_SONEK)
    if hal == "OKUNAMADI":
        return "H9: git deposu OKUNAMADI: %s" % ayr
    if hal == "TUTARSIZ":
        return "H9: git durumu TUTARSIZ (git kok esit diyor ama kok sinamasi reddetti)" + _H9_SONEK
    return "H9: git YOK (git programi PATH'te bulunamadi)" + _H9_SONEK


def _kapi_h9(F, N, O, kok, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H9 GERCEK (git) -----------------------------------------------
    if _git_kokte_mi(kok):
        r = subprocess.run(["git", "-C", kok, "log", "--oneline", "-1"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            r2 = subprocess.run(["git", "-C", kok, "status", "--porcelain"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
            kirli = len([x for x in (r2.stdout or "").split("\n") if x.strip()])
            # Izlenmeyen bir zincir/cipa GERCEK tarih degildir — git'in disinda kalmis demektir.
            izlenmeli = [_rel(y.zincir, kok),
                         _rel(y.snap, kok),
                         _rel(y.canli, kok)]
            for rel in izlenmeli:
                r3 = subprocess.run(["git", "-C", kok, "ls-files", "--error-unmatch", rel],
                                    capture_output=True, text=True)
                if r3.returncode != 0:
                    # KALEM 2 (besli-paket/IS_EMRI_H4_YOKSAYILAN.md, 7 Eyl 2026):
                    # soru isareti KALKAR — KALEM 1'in AYNI (paylasilan, en fazla
                    # bir kez hesaplanan) yoksayilan-dosya kumesiyle OLCULEBILIR.
                    # TEK `fail()` CAGRISI KORUNUR (sabotaj.py'nin fail() sayacini
                    # BOZMAMAK icin — iki ayri cagriya bolmek KAPSAMSIZ bir kor
                    # nokta daha acardi, olculdu): mesaj bir DEGISKENDE kurulur.
                    # M-5 bu ayrimi TEK bir kaliba indiren mutani sinar.
                    if rel in _h4_git_yoksayilan_dosyalar(kok):
                        _h9_sebep = ".gitignore yakaliyor (%s)" % _h4_kural_kaynagi(kok, rel)
                    else:
                        _h9_sebep = "henuz commit edilmemis (.gitignore'a takilmiyor)"
                    fail("H9", "git'te IZLENMIYOR: %s — %s" % (rel, _h9_sebep))
            N.append("H9: git var · son commit %s · calisma agacinda %d degisiklik"
                     % ((r.stdout or "").strip()[:40], kirli))
        else:
            # PAKETLEME DOGRULAMASI (v2.4.0, B listesinde YOKTU): `git log` HENUZ COMMIT
            # OLMAYAN bir depoda da sifirdan farkli doner. Eski mesaj bu hali "depo
            # okunamadi" diye rapor ediyordu — YANLIS TESHIS: depo pekala okunuyor,
            # yalnizca tarihi bos. Kullaniciyi olmayan bir izin/bozulma sorununu
            # aramaya yolluyordu. HUKUM DEGISMEDI (ikisi de OLCULEMEDI); yalniz
            # sebep dogru yaziliyor.
            _rg = subprocess.run(["git", "-C", kok, "rev-parse", "--git-dir"],
                                 capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
            if _rg.returncode == 0:
                O.append("H9: git deposu var ama HENUZ COMMIT YOK — izlenirlik "
                         "OLCULEMEDI (ilk commit'ten sonra olculur)")
            else:
                _sb = _ilk_satir_isaretli((r.stderr or _rg.stderr or "").strip())
                O.append("H9: git deposu OKUNAMADI%s" % ((": " + _sb) if _sb else ""))
    else:
        O.append(_h9_git_yok_cumlesi(kok))


# ----------------------------------------------- H10 ALT-BOLMESI (FAZ C)
# `_kapi_h10` (81 satir, CC 27) DORT parcaya bolundu; ince `_kapi_h10` en sona konur.
#
# 🔴 BURADA PARCALAR SAF DEGIL — VE OLMAMALI. h14/h4'te tasinan bolgelerde hukum
# cagrisi sifirdi; H10'da dordu de hukum basar. Bu yuzden hepsi F alir, `_h10_cit`
# ayrica O alir (kod bolgesinde gizlenen bloklar icin OLCULEMEDI hukmu basar).
# Gerekce 11 Agu 2026'da olculdu: hukum listesini DONDUREN bir parca yarida
# SystemExit atarsa o ana kadar toplanan bulgu KAYBOLUR. Uretec bunu artik
# mekanik olarak dogrular (KANAL KAPISI): bolgenin kullandigi her hukum kanali
# parcanin imzasinda BULUNMAK ZORUNDA.
#
# 🔴 `N.append` EBEVEYNDE KALDI: "%d blok / %d ayrik konu" notu YAPI taramasindan
# SONRA, SOZLUK denetiminden ONCE basilir. Sira sozlesmedir (faz0/sabotaj.py
# hukum cagrilarini lineno sirasina gore numaralandirir), bu yuzden not satiri
# tasinmadi — oldugu yerde, iki cagri arasinda duruyor.
#
# Parcalar arasi veri UC KENARDIR ve hepsi imzada gorunur:
#     bl    TEKILLIK -> ebeveyn (donus degeri)
#     say   TEKILLIK -> SOZLUK
#     _ham  CIT      -> YAPI


def _h10_sahiplik(O, bl):
    """md.7(a): motorun yazdigi her blok `sahip=` tasir. Alan YOKSA hukum
    OLCULEMEDI'dir — 'motorun' da 'projenin' de DENMEZ. Sessiz sahiplenme,
    ayrismayi olcmeyi bastan imkansiz kilar (bir blok kimin diye sorulamazsa
    iki defterin ayristigi da soylenemez).

    Eski defterlerde alan yoktur ve bu bir HATA DEGILDIR: `derle`/`bloklastir`
    blogu bir daha yazdiginda alan kendiliginden gelir."""
    sahipsiz = [oz.get("konu", "?") for _, _, oz in bl if not oz.get("sahip")]
    if sahipsiz:
        O.append("H10-SAHIP: %d blokta `sahip` alani YOK — sahiplik OLCULEMEDI "
                 "(sessizce sahiplenilmedi): %s%s"
                 % (len(sahipsiz), ", ".join(sahipsiz[:4]),
                    " …" if len(sahipsiz) > 4 else ""))
    return sahipsiz


def _h10_tekillik(F, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    bl = canli_bloklar(y)
    say = {}
    for _, _, oz in bl:
        k = oz.get("konu", "?")
        say[k] = say.get(k, 0) + 1
    for k, n in sorted(say.items()):
        if n > 1:
            fail("H10", "KONU TEKILLIGI KIRIK: '%s' icin canlida %d blok var — "
                        "eskisini emekli et (her anahtar icin SON deger tutulur)" % (k, n))
    return bl, say


def _h10_cit(F, O, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # Fable Bulgu 6: kapanmamis/ic-ice blok sayilmiyordu -> ayni konuda birikme SESSIZ kaliyordu.
    _ham = satirlar(y.canli)
    if kod_citi_dengesiz(_ham):
        fail("H10", "KAPANMAMIS KOD CITI — kod bolgesi dosyanin sonuna kadar uzuyor ve "
                    "icindeki BUTUN bloklar olcum disi kaliyor. Citi kapat.")
    # SESSIZ GIZLEME YASAK: cit dengeli olsa bile kod bolgesi gercek blok satirlarini
    # yutabilir (denetimde olculdu). Gizlenen her satir RAPORLANIR.
    _girintili = girintili_isaretler(_ham)
    if _girintili:
        fail("H10", "%d GIRINTILI blok isareti var — blok isareti SUTUN 0'da olmali; "
                    "girintili isaret hicbir olcume girmez (sessiz cift blok riski):"
             % len(_girintili))
        for _n0, _s0 in _girintili[:5]:
            F.append("      - satir %d: %s" % (_n0, _s0))
        F.append("      -> Yeni yazilan satirda: girintiyi kaldir (isareti sola daya).")
        F.append("      -> Devralinmis (cipa'daki) satirda ELLE DOKUNMA (H1 'KAYIP' der):")
        F.append("         python hafiza.py emekli <bas>-<son> --not \"eski blok arsive tasindi\"")
    _gizli = gizli_blok_satirlari(_ham)
    _cakisan = gizli_konu_cakismasi(_ham)
    if _cakisan:
        # TEHLIKELI hal: gizlenen blogun konusu CANLIDA da var -> konu tekilligi
        # sessizce delinmis olur (1. tur bulgusu tam olarak buydu).
        fail("H10", "%d gizli blok, CANLIDAKI bir blokla AYNI KONUYU tasiyor — konu "
                    "tekilligi SESSIZCE delinmis olur:" % len(_cakisan))
        for _n0, _k0 in _cakisan[:5]:
            F.append("      - satir %d: konu '%s' hem gizli hem canli" % (_n0, _k0))
        F.append("      -> Citi duzelt ya da ornegin konu adini degistir.")
    elif _gizli:
        # Konu cakismasi YOKSA: ya belge ornegi, ya tek basina gizlenmis bir blok.
        # Ikisi de VERI KAYBI degildir (H1 satirlari zaten sayar) ve ISI DURDURMAZ —
        # durdurmak, hafiza dosyasinin kendi bicimini belgelemesini yasaklardi.
        # Ama "olcume girmiyor" bir NOT degil, OLCEMIYORUM hukmudur: hukum satirinda
        # gorunmeli, yoksa "olculen her sey gecti" cumlesi kapsami abartir.
        O.append("H10: %d blok satiri KOD BOLGESINDE — o bloklar OLCULMEDI "
                 "(belge ornegi ise sorun yok; degilse citi duzelt): satir %s"
                 % (len(_gizli), ", ".join(str(g[0]) for g in _gizli[:5])))
    return _ham


def _h10_yapi(F, _ham):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    acik, hatali, asilan = None, [], None
    for _n, _s in enumerate(kod_disi(_ham), 1):
        if _s.startswith("## ") and acik is not None and asilan is None:
            asilan = (acik, _n, _s.strip()[:40])
        if BLOK_BAS.search(_s):
            if acik is not None:
                hatali.append("satir %d: onceki blok (satir %d) KAPANMADAN yeni blok aciliyor"
                              % (_n, acik))
            acik = _n; asilan = None
        elif BLOK_SON.search(_s):
            if acik is None:
                hatali.append("satir %d: acilmamis blok KAPATILIYOR" % _n)
            elif asilan:
                # BAGIMSIZ DENETIM (YUKSEK): kapanissiz bir blok + ILERIDEKI oksuz bir
                # kapanis, aradaki BOLUMLERI (KIRMIZI CIZGILER dahil) tek blok gosteriyordu;
                # `derle` hepsini arsive tasiyordu ve kapi ONCEDEN YESILDI. Blok bir
                # BASLIK sinirini asamaz — asiyorsa yapı bozuktur.
                hatali.append("satir %d: blok (satir %d) '%s' BASLIGINI asiyor — "
                              "kapanis isareti baskasina ait" % (_n, asilan[0], asilan[2]))
            acik = None; asilan = None
    if acik is not None:
        hatali.append("satir %d: blok ACIK KALDI (kapanis isareti yok)" % acik)
    for h0 in hatali[:5]:
        fail("H10", "BOZUK BLOK YAPISI — %s" % h0)


def _h10_sozluk(F, y, say):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    if os.path.isfile(y.konular):
        bilinen = set(re.findall(r"^\|\s*([a-z0-9-]+)\s*\|", oku(y.konular), re.M))
        bilinen -= {"konu"}
        bilinen = {b for b in bilinen if set(b) != {"-"}}
        for k in say:
            if k not in bilinen:
                fail("H10", "KONULAR.md'de tanimsiz konu: '%s' (once sozluge ekle)" % k)


def _kapi_h10(F, N, O, y):
    # ---- H10 KONU TEKILLIGI (anahtar bazli sikistirma) -----------------
    bl, say = _h10_tekillik(F, y)
    _ham = _h10_cit(F, O, y)
    # md.7(a): SIRA ONEMSIZ ama YERI ONEMLI — bu cagri `_h10_tekillik` ile
    # `_h10_cit` ARASINA konulursa `faz0/h10_bolme_mutanti.py`'nin M-H10e (SIRA)
    # mutantinin capasi kirilir ve arac OLCULEMEDI verir. Olculdu: CI #58, uc
    # platformda kirmizi. Bir kapinin govdesine satir eklerken O KAPININ mutant
    # aracinin capalarina bakilir — `X.py` ile `X_mutanti.py` CIFTTIR.
    _h10_sahiplik(O, bl)
    _h10_yapi(F, _ham)
    N.append("H10: %d blok / %d ayrik konu" % (len(bl), len(say)))
    _h10_sozluk(F, y, say)
    return bl


# ----------------------------------------------- H11 ALT-BOLMESI (FAZ C)
# `_kapi_h11` (48 satir, CC 23) DORT parcaya bolundu; ince `_kapi_h11` en sona konur.
#
#   `_h11_numara`      no tekrari + numara boslugu          -> F
#   `_h11_govde`       durum 'kabul' ama govde bos          -> F   (DONGU ICINDEN)
#   `_h11_baglanti`    yerine-gecme cifti tutarli mi        -> F
#   `_h11_canli_link`  canli hafizanin karar linkleri       -> F
#
# 🔴 SIRA KORUNDU: GOVDE ayri bir donguye alinmadi, BAGLANTI dongusunun icinden
# cagriliyor. Ayri dongu olsaydi hukum sirasi (her ADR icin baglanti+govde)
# yerine (tum baglantilar sonra tum govdeler) olur ve altin kumenin bit-bit
# esdegerlik kapisi kirilirdi. Bolme davranisi degistirmez — sirayi da.
#
# H11 `O` kanalini HIC kullanmaz; `N` yalniz ince ebeveynde. Kanal kapisi bunu
# her kosumda AST ile olcer: KULLANDIGINI TASI, kullanmadigini tasima.
#
# UC KENAR, ucu de imzada:
#     harita   ebeveyn -> BAGLANTI ve CANLI LINK (iki tuketici)
#     k, m     BAGLANTI -> GOVDE (dongu ici)
#     ks       ebeveyn -> NUMARA, BAGLANTI  (ve ebeveynden H12'ye donus)


def _h11_numara(F, ks):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    nolar = [k["no"] for k in ks]
    if len(set(nolar)) != len(nolar):
        fail("H11", "ADR numarasi TEKRAR ediyor — numara asla yeniden kullanilmaz")
    for beklenen, k in zip(range(1, len(ks) + 1), sorted(ks, key=lambda x: x["no"])):
        if k["no"] != beklenen:
            fail("H11", "ADR numara BOSLUGU: %04d bekleniyordu, %04d bulundu" % (beklenen, k["no"]))
            break


def _h11_govde(F, k, m):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    if m.get("durum") == "kabul" and len(k["govde"]) < 200:
        fail("H11", "%s: durum 'kabul' ama govde neredeyse bos (bedeller/alternatifler yazilmamis)" % k["dosya"])


def _h11_baglanti(F, ks, harita):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    for k in ks:
        m = k["meta"]
        yg = m.get("yerine-gecen", "-")
        ya = m.get("yerini-aldigi", "-")
        # Y-3: ADR on-bilgisi ELLE yazilir; 'yerine-gecen: abc' ham ValueError veriyordu.
        # Burasi bir KAPI; cokmek yerine BULGU vermeli.
        if yg not in ("-", "", None):
            if not str(yg).strip().isdigit():
                fail("H11", "%s: yerine-gecen SAYI DEGIL ('%s') — karar numarasi bekleniyor"
                     % (k["dosya"], yg))
            else:
                t = harita.get(int(str(yg).strip()))
                if not t:
                    fail("H11", "%s: yerine-gecen %s yok" % (k["dosya"], yg))
                elif t["meta"].get("yerini-aldigi") != "%04d" % k["no"]:
                    fail("H11", "%s <-> %s: yerine-gecme baglantisi TEK YONLU" % (k["dosya"], t["dosya"]))
                if m.get("durum") != "yerine-gecildi":
                    fail("H11", "%s: yerine-gecen dolu ama durum '%s'" % (k["dosya"], m.get("durum")))
        if ya not in ("-", "", None):
            if not str(ya).strip().isdigit():
                fail("H11", "%s: yerini-aldigi SAYI DEGIL ('%s')" % (k["dosya"], ya))
            elif int(str(ya).strip()) not in harita:
                fail("H11", "%s: yerini-aldigi %s yok" % (k["dosya"], ya))
        _h11_govde(F, k, m)


def _h11_canli_link(F, y, harita):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    for m in re.findall(r"kararlar/(\d{4})-[a-z0-9-]+\.md", oku(y.canli)):
        t = harita.get(int(m))
        if not t:
            fail("H11", "canli hafiza olmayan bir karara link veriyor: %s" % m)
        elif t["meta"].get("durum") == "yerine-gecildi":
            fail("H11", "canli hafiza YERINE GECILMIS karara link veriyor: %s (guncelini yaz)" % m)


def _kapi_h11(F, N, O, y):
    # ---- H11 KARAR BUTUNLUGU (ADR) -------------------------------------
    ks = adr_listesi(y)
    if ks:
        harita = {k["no"]: k for k in ks}
        _h11_numara(F, ks)
        _h11_baglanti(F, ks, harita)
        _h11_canli_link(F, y, harita)
        N.append("H11: %d karar · %d kabul" % (len(ks), sum(1 for k in ks if k["meta"].get("durum") == "kabul")))
    else:
        N.append("H11: henuz karar dosyasi yok")
    return ks


# ----------------------------------------------- H12 ALT-BOLMESI (FAZ C)
# `_kapi_h12` (46 satir, CC 25) UC parcaya bolundu; ince `_kapi_h12` en sona konur.
#
# 🔴 BU BOLMEDE KALIBIN IKI UCU DA VAR:
#   `_h12_tazelik`        UC kanali birden kullanir (F · N · O) -> ucunu de ALIR
#   `_h12_sapma_haritasi` HIC hukum basmaz (olculdu: 0)         -> SAF, kanal ALMAZ
#   `_h12_sapma_hukmu`    F ve N kullanir                       -> ikisini ALIR
# Uretec bunu her kosumda AST ile olcer (KANAL KAPISI); imza eksikse YAZMAZ.
# Kullanilmayan kanali tasitmak da bir maliyet olurdu: "koruma" adi altinda
# olculmemis parametre birikir. Olcut tek: KULLANDIGINI TASI.
#
# Parcalar arasi veri IKI KENARDIR ve ikisi de imzada gorunur:
#     t_son    TAZELIK -> ebeveyn (donus degeri; H14 bunu kullanir)
#     en_yeni  SAPMA HARITASI -> SAPMA HUKMU


# KALEM 3 (Onur kilidi 6 Eyl 2026, IS_EMRI_DEVRAL.md): hafiza defterlerine
# dokunan SON COMMIT'in tarihi (t_git) BURADA (H12) bir kez hesaplanir; H14
# (asagida, _h14_hukum icinde) AYNI degeri bu yan-kanaldan okur — ayni sorgu
# iki kez kosturulmaz. Desen `_H4_HARIC_SON`/`_KAPI_KOK` ile aynidir.
_H14_T_GIT_SON = [None]

# KALEM H14-DEVRAL (besli-paket/IS_EMRI_H14_DEVRALMA_KAYITLI_MUAFIYET.md, 19 Eki 2026, Onur kilidi 07:37 "kayitli muafiyet olur"): taze `devral`da hafiza
# damgasi = bugun, uyuyan projenin son degisikligi eski => ilk `kapi` her zaman `[H14] ... ILERIDE` FAIL (Momentum d4b5417: 40 gun) — sebepsiz kirmizi.
# Duz sure muafiyeti REDDEDILDI (o pencerede uydurma damgayi gizler). Cozum: `devral` devralma olayini MUHURLU kayda yazar (DEVIR zincir halkasinin `ek`i;
# halka hash'i `ek`i kapsar, `zincir_dogrula` elle degisikligi KIRIK sayar): `devralma_tarihi` (ISO gun) + `proje_son_t` (devral aninda `_h14_en_yeni` ile
# OLCULEN proje son degisikligi, epoch). H14 ILERIDE kolu UC kosul BIRLIKTE tutarsa FAIL yerine UYARI basar: (a) muhurlu kayit var, (b) damga devralma
# gununu gecmemis, (c) proje o gunden beri degismemis. Biri tutmazsa bugunku FAIL BIREBIR. GERIDE ve es kollarina dokunulmaz. Cell: `_H14_T_GIT_SON` deseni.
_H14_MUAFIYET = [None]


def _h12_hafiza_git_tarihi(y, rc):
    """Hafiza defterlerine (canli + hafiza_dizini + ek_arsiv_dosyalari) DOKUNAN
    SON COMMIT'in tarihi. `_h14_git_durumu`nun PROJE tarafiyla KARISTIRILMAZ —
    bu sorgu yalniz HAFIZA defterlerinedir, TEK toplu `git log` yeter.

    Git yoksa/sorgu duserse None doner -> H12/H14 davranisi BIREBIR eskisi
    gibi kalir (KALEM 3 (e)). Yeni yapilandirma anahtari YOK, sifir bagimlilik."""
    kok = y.kok
    if not _git_kokte_mi(kok):
        return None
    yollar = [_rel(y.canli, kok), _rel(y.h, kok)] + list(rc.get("ek_arsiv_dosyalari") or [])
    # B2 (4 Eki 2026): `.gitkeep` DEFTER DEGILDIR. `y.h` bir DIZIN pathspec'i oldugu icin icindeki `.gitkeep`e
    # dokunan bir commit (onarim, yeniden yazim) "defterlere dokunan son commit" sayiliyor ve H12 cumlesini
    # YANLIS teshise ceviriyordu (hukum FAIL kalir, mesaj "defterler git'te ... commit'lenmis" derdi; OLCULDU).
    yollar += [":(exclude,glob)**/.gitkeep"]
    try:
        r = subprocess.run(["git", "-C", kok, "log", "-1", "--format=%ct", "--"] + yollar,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
    except Exception:                                  # noqa: BLE001 — git YOK/bozuk korunur
        return None
    if r.returncode != 0 or not (r.stdout or "").strip().isdigit():
        return None
    return _dt.date.fromtimestamp(int(r.stdout.strip()))


def _h12_tazelik(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    gun = rc["bayatlik_gun"]
    m = re.search(r"Son g[uü]ncelleme:\s*(.{0,40})", oku(y.canli))
    t_son = tarih_coz(m.group(1)) if m else None
    if t_son and t_son > _dt.date.today():
        fail("H12", "'Son guncelleme' GELECEKTE (%s) — gecersiz. Saat kaymasi ya da yazim hatasi; "
                    "bu hal iki tazelik kapisini birden susturur." % t_son.isoformat())
        t_son = None
    _H14_T_GIT_SON[0] = _h12_hafiza_git_tarihi(y, rc) if t_son else None
    if t_son:
        d = (_dt.date.today() - t_son).days
        if d > gun:
            # KALEM 3 (d): git, damgadan SONRA hafiza defterlerine dokunan bir
            # commit biliyorsa (t_git > t_son) "guncellenmemis" hukmu YANLIS
            # TESHISTIR — kayit BIRAKILMIS, yalniz damga DONMUS. Boyle degilse
            # (git yok/sorgu dustu/t_git<=t_son) eski cumle BIREBIR korunur (e);
            # gercek "kayit birakilmadi" hali yumusatilmaz.
            t_git = _H14_T_GIT_SON[0]
            if t_git and t_git > t_son:
                fail("H12", "beyan edilen tarih %d gundur yenilenmemis (tavan %d gun) — "
                            "defterler git'te %s tarihinde commit'lenmis, damga %s diyor"
                     % (d, gun, t_git.isoformat(), t_son.isoformat()))
            else:
                fail("H12", "canli hafiza %d gundur guncellenmemis (tavan %d gun)" % (d, gun))
        else:
            N.append("H12: son guncelleme %d gun once (%s)" % (d, t_son.isoformat()))
    elif m:
        O.append("H12: 'Son guncelleme' satiri var ama tarih COZULEMEDI (%r) — bayatlik OLCULEMIYOR"
                 % m.group(1).strip()[:30])
    else:
        fail("H12", "'Son guncelleme: ...' satiri yok — bayatlik olculemiyor")
    return t_son


def _h12_sapma_haritasi(y, ks):
    # sapma: bir konuda canli bloktan DAHA YENI fragman/karar var mi?
    en_yeni = {}
    for d0 in (y.gunluk, y.gunluk_ars):
        if os.path.isdir(d0):
            for f in os.listdir(d0):
                if f.endswith(".md"):
                    meta, _ = fragman_coz(os.path.join(d0, f))
                    if meta and meta.get("konu"):
                        k = slug(meta["konu"]); t = meta.get("tarih", "")
                        if t > en_yeni.get(k, ""):
                            en_yeni[k] = t
    for k in ks:
        kk = slug(k["meta"].get("konu", "")); t = k["meta"].get("tarih", "")
        if kk and t > en_yeni.get(kk, ""):
            en_yeni[kk] = t
    return en_yeni


def _h12_sapma_hukmu(F, N, y, bl, en_yeni):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    for _, _, oz in bl:
        k, g = oz.get("konu", "?"), oz.get("guncel", "")
        if k in en_yeni and en_yeni[k] > g:
            fail("H12", "CANLI BAYAT: '%s' blogu %s tarihli ama o konuda %s tarihli daha yeni "
                        "kayit var — derle (hafiza.py derle)" % (k, g or "?", en_yeni[k]))
    if os.path.isdir(y.gunluk):
        bekleyen = [f for f in os.listdir(y.gunluk) if f.endswith(".md")]
        if bekleyen:
            N.append("H12: %d fragman DERLENMEYI bekliyor" % len(bekleyen))


# KALEM TD-K3 (besli-paket/IS_EMRI_TERSINE_DONUS.md, Onur kilidi 8 Ara 2026, AÇIK3 "yalniz H12"). OLCULDU (tdB4a kur · tdB4b docs/ADR): canli dosya derlendikten
# SONRA karar dizinine yeni ADR eklenip `derle` unutulunca H12 iki yolda da YESIL kaliyordu (mevcut sapma haritasi yalniz ayni KONUDA canli BLOK varsa
# bakar). Karar dizinleri = `kararlar/` (kur) + kayitli `karar_dizini`. ADR zamani: izlenen ve calisma agaci TEMIZ dosyada `git log` SON COMMIT zamani,
# degilse (izlenmeyen/degismis ya da git yok) mtime; canli dosya AYNI kuralla. En yeni ADR canlidan YENIYSE (git-git/git-mtime: `>`, mtime-mtime: 120 sn
# tolerans — ardisik yazilan dosyalar kosum hizina bagli kalmasin; SINIR: derle'den <120 sn sonra eklenen ADR mtime kolunda yakalanmaz) H12 FAIL (mevcut kanal; yeni exit yok). `derle` canliyi yeniden yazinca canli mtime ADR'yi gecer ve hukum SUSAR.
# Satir kaynagi (git/mtime) YAZAR. Not: `derle` fragman yoksa canliya dokunmaz; once `not` gerekir (satirda beyan).
_H12_KARAR_TOLERANS = 120


def _h12_git_zamanlari(kok, yollar_rel):
    """-> ({rel: son_commit_epoch}, {kirli rel}) ya da None (git yok/sorgu dustu). TEK `git log` + TEK `git status`; `kok` git KOKU olmali."""
    ortam = dict(os.environ, LC_ALL="C")
    try:
        lg = subprocess.run(["git", "-C", kok, "-c", "core.quotepath=off", "log", "--format=%ct", "--name-only", "--no-renames", "--"] + yollar_rel,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, env=ortam)
        st = subprocess.run(["git", "-C", kok, "-c", "core.quotepath=off", "status", "--porcelain", "-uall", "--"] + yollar_rel,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, env=ortam)
    except Exception:                                  # noqa: BLE001 — git YOK/bozuk korunur: mtime kolu
        return None
    if lg.returncode != 0 or st.returncode != 0:
        return None
    son, simdiki = {}, None
    for s in (lg.stdout or "").split("\n"):
        s = s.strip()
        if re.fullmatch(r"\d{9,12}", s):
            simdiki = int(s)
        elif s and simdiki is not None:
            son.setdefault(s, simdiki)
    kirli = set()
    for s in (st.stdout or "").split("\n"):
        if len(s) > 3:
            kirli.add(s[3:].strip().strip('"'))
    return son, kirli


def _h12_karar_bayat(F, rc, y):
    """Karar dizininde canlidan YENI (derlenmemis) ADR varsa `[H12] CANLI BAYAT: karar dizininde derlenmemis ADR var (<dosya>, <tarih>; kaynak ...) — derle`."""
    kok = y.kok
    kd = _karar_dizini_rc(rc)
    yollar = []
    yol = os.path.join(kok, *kd.split("/")) if kd else ""
    if kd and os.path.isdir(yol) and not kok_disina_mi(kok, yol):
        yollar += [os.path.join(yol, ad) for ad in _karar_adlari(kok, kd)]
    yollar += [os.path.join(y.kararlar, k["dosya"]) for k in adr_listesi(y)]
    if not yollar or not os.path.isfile(y.canli):
        return
    git = _h12_git_zamanlari(kok, [_rel(y.canli, kok)] + [_rel(os.path.dirname(p), kok) for p in sorted(set(yollar))]) if _git_kokte_mi(kok) else None

    def zaman(p):
        r = _rel(p, kok)
        if git and r in git[0] and r not in git[1]:
            return git[0][r], "git"
        try:
            return int(os.path.getmtime(p)), "mtime"
        except OSError:
            return 0, "mtime"
    adr = max(((zaman(p), os.path.basename(p)) for p in yollar), key=lambda x: (x[0][0], x[1]))
    (t_adr, k_adr), ad = adr
    t_canli, k_canli = zaman(y.canli)
    tol = _H12_KARAR_TOLERANS if (k_adr == "mtime" and k_canli == "mtime") else 0
    if t_adr > t_canli + tol:
        F.append("[H12] CANLI BAYAT: karar dizininde derlenmemis ADR var (%s, %s; kaynak: %s) — derle (fragman yoksa once hafiza.py not)"
                 % (ad, _dt.date.fromtimestamp(t_adr).isoformat(), "git son commit" if k_adr == "git" else "mtime"))


def _kapi_h12(F, N, O, rc, y, bl, ks):
    # ---- H12 BAYATLIK --------------------------------------------------
    t_son = _h12_tazelik(F, N, O, rc, y)
    en_yeni = _h12_sapma_haritasi(y, ks)
    _h12_sapma_hukmu(F, N, y, bl, en_yeni)
    _h12_karar_bayat(F, rc, y)
    return t_son


def _kapi_h13(F, N, O, kok, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H13 SAKLAMA PLANI ---------------------------------------------
    if not os.path.isfile(y.plan):
        fail("H13", "SAKLAMA_PLANI.md yok — emeklilik karari yaziya dokulmemis")
    else:
        pt = oku(y.plan)
        seriler = re.findall(r"^\|\s*([^|]+?)\s*\|", pt, re.M)
        seriler = [s for s in seriler if s and not set(s) <= set("-: ") and s.lower() != "seri"]
        if len(seriler) < 3:
            fail("H13", "SAKLAMA_PLANI.md'de anlamli seri yok (en az 3 bekleniyor)")
        else:
            N.append("H13: %d seri tanimli" % len(seriler))
        for t in rc["arsiv_turleri"]:
            d0 = os.path.join(kok, "arsiv", t)
            if os.path.isdir(d0) and os.listdir(d0):
                if not re.search(r"(?<![a-z0-9_])" + re.escape(t.lower()) + r"(?![a-z0-9_])",
                                 pt.lower()):
                    fail("H13", "PLANSIZ SERI: 'arsiv/%s' dolu ama SAKLAMA_PLANI'nda gecmiyor" % t)


def _kapi_h15(F, N, O, rc, y):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    # ---- H15 POLITIKA (kapilarin kendisi gevsetildi mi) -----------------
    # BAGIMSIZ DENETIM DERSI: H15'in mesaji "bilincliyse gerekce yaz ve muhurle" diyordu
    # ama gerekceyi OKUYAN kod YOKTU -> yerine getirilemeyen talimat + kalici kirmizi
    # kilit (buyuk bir dosyayi `devral` eden proje disari cikamiyordu). Artik gerekce
    # GERCEKTEN okunur; ama gerekce zincire girdigi icin (politika:.hafizarc) BEYANSIZ
    # yazilamaz — muhursuz degistirilirse H0 yakalar. Yani gevseklik gizlenemez, ITIRAF EDILIR.
    pg = rc.get("politika_gerekce") or {}
    def _politika(anahtar, kosul, mesaj):
        if not kosul:
            return
        gerekce = str(pg.get(anahtar, "")).strip()
        if len(gerekce) >= 15:
            # BAGIMSIZ DENETIM: beyanli gevseklik NOT'a yazilinca nihai hukum
            # "YESIL — olculen her sey gecti" diyordu; oysa o kapi ARTIK OLCMUYOR.
            # Aracin kendi ilkesi: "olcemedigine OLCEMIYORUM der". Artik O'ya gider,
            # sayaca girer ve hukum satirinda gorunur.
            O.append("H15: '%s' BEYANLA GEVSETILDI -> bagli kapi(lar) ARTIK OLCMUYOR — %s"
                     % (anahtar, gerekce[:70]))
        else:
            fail("H15", mesaj + "\n"
                 "      Bilincliyse .hafizarc'a gerekce yaz (en az 15 karakter):\n"
                 "        \"politika_gerekce\": { \"%s\": \"neden\" }\n"
                 "      sonra: python hafiza.py muhur \"politika gerekcesi yazildi\"" % anahtar)
    _politika("kural_isaretleri", not rc.get("kural_isaretleri"),
              "POLITIKA GEVSETILMIS: kural_isaretleri BOS — H7 ve emekli kural korumasi FIILEN KAPALI.")
    _politika("tavan_kb", rc["tavan_kb"] > 1000,
              "POLITIKA GEVSETILMIS: tavan_kb=%s — H2 fiilen kapali." % rc["tavan_kb"])
    _politika("zorunlu_bolumler", not rc.get("zorunlu_bolumler"),
              "POLITIKA GEVSETILMIS: zorunlu_bolumler BOS — H3 fiilen kapali.")
    # FABLE 3. TUR · B-8: tavan_kb absurt degerde itiraf uretiyordu ama bayatlik_gun
    # ve hafiza_gecikme_gun uretmiyordu — ayni mekanizmanin KAPSAM bosluguydu.
    # Denetci "her gevsetme ayni beyan kapisindan gecmeli" dedi; haklı.
    _politika("bayatlik_gun", rc["bayatlik_gun"] > 3650,
              "POLITIKA GEVSETILMIS: bayatlik_gun=%s (>10 yil) — H12 fiilen kapali."
              % rc["bayatlik_gun"])
    _politika("hafiza_gecikme_gun", rc["hafiza_gecikme_gun"] > 3650,
              "POLITIKA GEVSETILMIS: hafiza_gecikme_gun=%s (>10 yil) — H14 fiilen kapali."
              % rc["hafiza_gecikme_gun"])
    if not os.path.isfile(y.konular):
        fail("H15", "KONULAR.md YOK — konu sozlugu disiplini kapali (H10'un yarisi olcmuyor).")
    _defter_bayt = sum(os.path.getsize(x) for x in
                       (y.kova, y.duzelt, y.tasinma, y.korunan, y.zincir)
                       if os.path.isfile(x))
    if _defter_bayt > 5 * 1024 * 1024:
        fail("H2", "DEFTERLER SISTI: %.1f MB (tavan 5 MB) — beyan defterleri her `derle` ile "
                   "buyur; arsivleme/kirpma gerekiyor." % (_defter_bayt / 1048576.0))
    else:
        N.append("H2: defterler %.0f KB" % (_defter_bayt / 1024.0))
    N.append("H15: politika %d kural isareti · tavan %s KB · gecikme %s gun%s"
             % (len(rc.get("kural_isaretleri") or []), rc.get("tavan_kb"),
                rc.get("hafiza_gecikme_gun"),
                (" · %d beyanli gevseklik" % len(pg)) if pg else ""))


# ----------------------------------------------- H14 ALT-BOLMESI (FAZ C)
# `_kapi_h14` (104 satir, CC 35) DORT parcaya bolundu. Parcalar KAPININ KENDI
# YERINDE ve KOSUM SIRASINDA durur; ince `_kapi_h14` en sona konur.
#
# 🔴 SIRA NEDEN BOYLE: faz0/sabotaj.py her hukum cagrisini (lineno, col)
# sirasina gore numaralandirir ve kapsam envanteri o numaralara baglidir.
# Parcalar baska bir sirayla yazilirsa numaralandirma kayar ve olcum
# karsilastirilamaz hale gelir.
#
# 🔴 UC PARCA NEDEN F/N/O ALMIYOR: 11 Agu 2026'da olculdu ve geri alindi —
# hukum listelerini DONDUREN bir parca yarida SystemExit atarsa o ana kadar
# toplanan bulgu KAYBOLUR. Koruma kanitsiz sokulmez; burada da sokulmuyor.
# Tasinan uc bolgede (git durumu · aday tarama · en yeni tarih) hukum cagrisi
# sayisi OLCULDU ve SIFIR — uretec bunu her kosumda yeniden olcer ve sifir
# degilse YAZMAZ. Kaybedilecek bulgu olmadigi icin saflik bir tercih degil,
# olcumle guvenli kilinmis bir sadelestirmedir (`_h1_kova_bek` ile ayni gerekce).
# `_h14_hukum` ise F ve N ALIR: butun fail()/N.append cagrilari orada yasar.
#
# `fail` ADI DEGISTIRILEMEZ: sabotaj.py cagrilari AST'te Name.id == "fail"
# diye arar. Ad degisirse hicbir hedef bulunmaz ve kapsam envanteri sessizce
# 0'a duser.
#
# Parcalar arasi veri TAM BES KENARDIR ve hepsi imzada gorunur:
#     git_var, kirli, izlenen   GIT DURUMU  -> EN YENI
#     adaylar                   ADAY TARAMA -> EN YENI
#     en_yeni_t, en_yeni_f      EN YENI     -> HUKUM


def _h14_git_durumu(kok):
    # Fable Bulgu 9: clone/checkout tum mtime'lari "simdi"ye ceker -> yanlis kirmizi.
    # Fable §3.1: ama HER dosyaya min(mtime, son-commit) uygulamak, COMMITLENMEMIS
    # calismayi da eski commit tarihine indiriyordu -> H14'un VAR OLUS NEDENI
    # ("calisildi, kayit birakilmadi") en yaygin halde sessizce kapaniyordu.
    # Dogru ayrim, dosyanin git'e gore DURUMU:
    #   KIRLI (degismis/izlenmeyen) -> mtime GERCEK calisma zamanidir, aynen kullan.
    #   TEMIZ  (izlenen, degismemis) -> mtime clone artefakti olabilir; ICERIK tarihi kullan.
    # Ayrica bu, dosya-basina `git log` cagrisini de bitirir (2000 dosyada ~5 sn -> 2 cagri).
    # BAGIMSIZ DENETIM — YUKSEK (bu kullanicida yuksek isabet): `git status --porcelain`
    # ASCII-DISI yollari C-kacisli olarak TIRNAKLAR ("\303\247al\304\261..."); onceki
    # ayristirma tirnagi atip kacisi cozmuyordu, dolayisiyla TURKCE ADLI her dosya
    # "temiz" sayilip mtime'i yok sayiliyordu -> Turkce adli dosyada calismak H14'e
    # GORUNMUYORDU. Cozum: -z (NUL ayrac) — git bu kipte HIC tirnaklamaz/kacislamaz.
    #
    # IKINCI KUSUR: .gitignore'lu dosyalar `git status`ta gorunmedigi icin "temiz"
    # sinifina dusuyor, `git log` de onlar icin bir sey dondurmuyordu -> mtime'lari
    # TAMAMEN devre disi kaliyordu (v2.1.0'a gore REGRESYON). Cozum: IZLENEN dosya
    # listesini ayrica al; izlenmeyen her dosya (ignore'lu dahil) mtime ile olculur.
    git_var = _git_kokte_mi(kok)
    kirli, izlenen = set(), set()
    if git_var:
        def _git_z(*args):
            r = subprocess.run(["git", "-C", kok] + list(args), capture_output=True)
            if r.returncode != 0:
                return None
            return [x.decode("utf-8", "replace")
                    for x in (r.stdout or b"").split(b"\0") if x]
        durum = _git_z("status", "--porcelain", "-z", "-uall")
        izler = _git_z("ls-files", "-z")
        if durum is None or izler is None:
            git_var = False                          # git konusmuyorsa mtime'a don
        else:
            izlenen = set(izler)
            atla = False
            for oge in durum:
                if atla:                             # 'R'/'C' kayitlarinin ESKI adi
                    atla = False; continue
                if len(oge) > 3:
                    kirli.add(oge[3:])
                    if oge[0] in ("R", "C"):         # -z kipinde eski ad AYRI ogedir
                        atla = True
    return git_var, kirli, izlenen


def _asistan_saf_yollar(kok, y):
    """P3.1 K3: `.hafizarc asistan` listesindeki dosyalardan motorun YARATTIGI ve hic dokunulmamis olanlar (icerik == uretilen govde, satir sonu
    normallesir). Durumsuz: yaratilan/eklenen ayrimi ICERIKTEN olculur (rc yazimi zincir halkasindan once, dosya yazimi sonra — sira cakisir).
    Kullanici metni tasiyan (EKLENDI) ya da sonradan duzenlenen dosya proje dosyasi KALIR."""
    istek, saf = rc_oku(kok).get("asistan", []), set()
    govde = "\n".join(_asistan_blok(_rel(y.canli, kok))) + "\n"
    for anahtar, rel in _ASISTAN_DOSYA:
        p = os.path.join(kok, *rel.split("/"))
        if anahtar in istek and os.path.isfile(p) and oku(p).replace("\r\n", "\n") == (_ASISTAN_MDC_ON if anahtar == "cursor" else "") + govde:
            saf.add(rel)
    return saf


def _h14_adaylar(kok, y):
    haric = {".git", "node_modules", "__pycache__", ".venv", "arsiv", "gunluk", "dist", "build"}
    saf = _asistan_saf_yollar(kok, y)
    adaylar = []                                     # (rel, mtime)
    for r0, d0, f0 in os.walk(kok):
        d0[:] = [d for d in d0 if d not in haric]
        for f in f0:
            if f in (os.path.basename(y.canli), RC_AD, "KONULAR.md", "SAKLAMA_PLANI.md",
                     os.path.basename(y.kural)):
                continue
            if f.startswith(".") or f.endswith((".pyc", ".log", ".tmp")):
                continue
            p0 = os.path.join(r0, f)
            try:
                m0 = os.path.getmtime(p0)
            except OSError:
                continue
            if _rel(p0, kok) in saf:                 # P3.1 K3: motorun yarattigi asistan dosyasi proje degisikligi DEGIL
                continue
            adaylar.append((_rel(p0, kok), m0))
    return adaylar


# KALEM H14-KOMUT-SATIRI (besli-paket/IS_EMRI_H14_KOMUT_SATIRI.md, 6 Eki 2026, Onur kilidi sik (a)). OLCULDU (mozilla/fxa,
# 8.335 izlenen dosya, yollarin toplami ~509.000 kr): `kapi` exit 3 `FileNotFoundError: [WinError 206]` — Windows komut satiri
# ~32.767 karakter. Eski obekleme 400 YOL sayiyordu (yol UZUNLUGU degil): uzun yollarda 400 yol sinirin ustune cikar.
# Yollar girdi SIRASIYLA parcalara bolunur; her parcada yollarin karakter toplami (+1 ayrac) <= `_GIT_YOL_BUTCE`; sonuc =
# parcalarin EN BUYUK `%ct`'si. Basarisiz/bos parca bugunku tek cagrinin davranisiyla AYNI sessizlikle atlanir. Tek yol
# butceyi asarsa kendi parcasini olusturur (bolunemez). L5032 (`_h12_hafiza_git_tarihi`) BILEREK bunu kullanmaz: yollari
# `HAFIZA_*.md` arsiv dosyalari kadardir (proje dosya sayisiyla BUYUMEZ) ve hata halinde exit 3 degil `None` doner.
_GIT_YOL_BUTCE = 8000


def _yol_parcalari(yollar, butce=_GIT_YOL_BUTCE):
    """Yollar -> parcalar (girdi sirasi korunur); her parcanin karakter toplami (+1 ayrac / yol) <= butce
    (tek basina asan yol kendi parcasi)."""
    parca, toplam = [], 0
    for yol in yollar:
        if parca and toplam + len(yol) + 1 > butce:
            yield parca
            parca, toplam = [], 0
        parca.append(yol)
        toplam += len(yol) + 1
    if parca:
        yield parca


def _git_son_ct(kok, yollar):
    """`yollar`a dokunan EN YENI commit'in `%ct`'si (parcalarin en buyugu) ya da None (hic parca sonuc vermedi)."""
    en = None
    for parca in _yol_parcalari(yollar):
        rg = subprocess.run(["git", "-C", kok, "log", "-1", "--format=%ct", "--"] + parca,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if rg.returncode == 0 and (rg.stdout or "").strip().isdigit():
            ct = int(rg.stdout.strip())
            if en is None or ct > en:
                en = ct
    return en


def _h14_en_yeni(kok, adaylar, git_var, kirli, izlenen):
    en_yeni_t, en_yeni_f = None, None
    temiz = []
    for rel0, m0 in adaylar:
        # TEMIZ sinifi = git'in IZLEDIGI ve degismemis dosya. Izlenmeyen (yeni ya da
        # .gitignore'lu) her dosya mtime ile olculur — orasi tam da "kayit birakilmayan
        # calismanin" yasadigi yer.
        if git_var and rel0 in izlenen and rel0 not in kirli:
            temiz.append(rel0)                       # icerik tarihi toplu sorulacak
            continue
        if en_yeni_t is None or m0 > en_yeni_t:      # kirli/izlenmeyen ya da git yok
            en_yeni_t, en_yeni_f = m0, rel0
    if temiz:
        # Bu dosyalardan HERHANGI birine dokunan EN YENI commit (aradigimiz maksimum: dosya-basina sorulmaz).
        ct = _git_son_ct(kok, temiz)
        if ct is not None and (en_yeni_t is None or ct > en_yeni_t):
            en_yeni_t, en_yeni_f = ct, "(commit'li dosyalar)"
    return en_yeni_t, en_yeni_f


def _h14_hukum(F, N, gecikme, t_son, en_yeni_t, en_yeni_f):
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    if en_yeni_t is None:
        N.append("H14: karsilastirilacak proje dosyasi yok")
    else:
        d_proje = _dt.date.fromtimestamp(en_yeni_t)
        fark = (d_proje - t_son).days
        if fark < -gecikme:
            devral = _H14_MUAFIYET[0]               # KAYITLI devralma muafiyeti (`_h14_muafiyet`; uc kosul birlikte) ya da None
            if devral:
                N.append("[H14] UYARI devralma ani: proje %d gundur uyuyor (devral %s); "
                         "proje degisince ya da damga ilerleyince normal hukum doner" % (-fark, devral))
            else:
                fail("H14", "hafiza tarihi proje dosyalarindan %d gun ILERIDE — tutarsiz." % (-fark))
        elif fark > gecikme:   # UC AYRIK YOL: ILERIDE / GERIDE / es (FAZC_H14_RAPOR §6)
            # KALEM 3 (Onur kilidi 6 Eyl 2026, IS_EMRI_DEVRAL.md): OLCULDU — bu
            # kol "hafiza tarafi"ni t_son'dan (BEYAN) okuyordu, "proje tarafi"ni
            # git'ten (KANIT) okuyordu; git elinin altindayken hafiza defterlerine
            # dokunan SON COMMIT'e (t_git, H12'de hesaplanip yan-kanaldan okunur)
            # HIC bakilmiyordu. t_git > t_son ise kayit ASLINDA BIRAKILMISTIR,
            # yalniz damga DONMUSTUR — "kayit birakilmadi" burada YANLIS
            # TESHISTIR. HUKUM GEVSEMEZ: iki halde de FAIL, exit hala 1.
            t_git = _H14_T_GIT_SON[0]
            if t_git and t_git > t_son:
                fail("H14", "HAFIZA YAZILDI, TARIH DAMGASI DONMUS: defterler %s tarihinde "
                            "commit'lendi ama '> Son guncelleme:' %s diyor"
                     % (t_git.isoformat(), t_son.isoformat()))
                F.append("      -> Damgayi yenile: hafiza.py not ... sonra hafiza.py derle")
            else:
                fail("H14", "PROJE ILERLEDI, HAFIZA ILERLEMEDI: en yeni degisiklik %s (%s), "
                            "hafiza %s -> %d gun geride (tavan %d)."
                     % (d_proje.isoformat(), en_yeni_f, t_son.isoformat(), fark, gecikme))
                F.append("      -> Calisildi ama kayit birakilmadi. hafiza.py not ... sonra hafiza.py derle")
        else:
            N.append("H14: hafiza projeyle es (en yeni degisiklik %s, hafiza %s)"
                     % (d_proje.isoformat(), t_son.isoformat()))


def _h14_proje_son(y):
    """Devral ANINDAKI proje son degisikligi (epoch) — `_kapi_h14` ile AYNI olcum (`_h14_en_yeni`); olculemezse None (muafiyet o zaman VERILMEZ)."""
    try:
        gv, kr, iz = _h14_git_durumu(y.kok)
        return _h14_en_yeni(y.kok, _h14_adaylar(y.kok, y), gv, kr, iz)[0]
    except (Exception, SystemExit):  # noqa: BLE001 - olcum arizasi `devral`i DUSURMEZ; kayitta None => muafiyet yok (bugunku FAIL)
        return None


def _devral_ek(y, ek):
    """KALEM 1: DEVIR halkasinin `ek`ine devralma olayini yazar. Halka hash'i `ek`i kapsar => kayit MUHURLUDUR (elle degisiklik halkayi KIRIK yapar)."""
    kayit = dict(ek)
    kayit["devralma_tarihi"] = bugun()
    kayit["proje_son_t"] = _h14_proje_son(y)
    return kayit


def _devral_kaydi(y):
    """MUHURLU devralma kaydi -> (devralma_tarihi: date, proje_son_t) | None. Zincir DOGRULANAMIYORSA (halka KIRIK / bozuk / bos) kayit SAYILMAZ: elle
    eklenen ya da duzenlenen kayit sahte (muhur disi). `~` onekli mtime ISARETI hukum degildir (H0 ile ayni ayrim). Zincir anahtarsizdir (bilinen sinir)."""
    try:
        if not os.path.isfile(y.zincir) or any(not h.startswith("~") for h in zincir_dogrula(y)):
            return None
        halkalar = jsonl_yukle(y.zincir, ["halka"])
    except (Exception, SystemExit):  # noqa: BLE001 - okunamayan zincir = kayit yok; H0 hukmunu kendisi basar
        return None
    for k in reversed(halkalar):
        ek = k.get("ek")
        if k.get("tur") == "DEVIR" and isinstance(ek, dict):
            try:
                return _dt.date.fromisoformat(ek["devralma_tarihi"]), ek["proje_son_t"]
            except (KeyError, ValueError, TypeError):
                return None
    return None


def _h14_muafiyet(y, t_son, en_yeni_t, en_yeni_f, gecikme):
    """KALEM 2: ILERIDE iken devralma muafiyeti -> devralma_tarihi (ISO) | None. UC kosul birlikte: (a) muhurlu devralma kaydi var · (b) damga devralma
    gununu GECMEMIS (`t_son <= devralma_tarihi`) · (c) proje o gunden beri degismemis (`en_yeni_t == proje_son_t`). ILERIDE degilse kayit hic okunmaz."""
    if en_yeni_t is None or (_dt.date.fromtimestamp(en_yeni_t) - t_son).days >= -gecikme:
        return None
    kayit = _devral_kaydi(y)
    if not kayit:
        return None
    tarih, proje_son = kayit
    if t_son > tarih:
        return None
    if en_yeni_f is None or en_yeni_t != proje_son:
        return None
    return tarih.isoformat()


def _kapi_h14(F, N, O, kok, rc, y, t_son):
    # ---- H14 DISIPLIN (proje ilerledi mi, hafiza ilerledi mi) -----------
    gecikme = rc["hafiza_gecikme_gun"]
    if gecikme <= 0:
        O.append("H14: hafiza_gecikme_gun=0 — disiplin kapisi KAPALI (bilincli)")
    elif not t_son:
        O.append("H14: hafiza tarihi cozulemedi — disiplin OLCULEMIYOR")
    else:
        git_var, kirli, izlenen = _h14_git_durumu(kok)
        adaylar = _h14_adaylar(kok, y)
        en_yeni_t, en_yeni_f = _h14_en_yeni(kok, adaylar, git_var, kirli, izlenen)
        _H14_MUAFIYET[0] = _h14_muafiyet(y, t_son, en_yeni_t, en_yeni_f, gecikme)
        _h14_hukum(F, N, gecikme, t_son, en_yeni_t, en_yeni_f)


def _kapi_h16(F, N, O, y):
    """H16 YAPI (Onur kilidi 12+17 Agu 2026, YAPI_KAPISI_TASARIM.md).

    OLCULDU: `kapi` yalnizca `y.h`in dizin olup olmadigina bakiyordu
    (`_kapi_govde` @ eski `yol_on_kontrol(dizinler=(y.h,), …)`); diger UC
    dizin (`y.gunluk` · `y.gunluk_ars` · `y.kararlar`) hem "dizin degil" hem
    "proje disina kacis" sinifinda TAMAMEN OLCULMUYORDU — bozuk projede
    `kapi` exit 0 (YEŞİL) diyordu ve stdout/stderr'de dizin adi HIC gecmiyordu
    (grep sayimi 0): hukum yalniz yanlis degil, GIZLIYDI. `derle` ayni bozmayi
    TEMIZ hata ile yakaliyordu — bilgi URUNDE vardi, OLCUM KAPISINDA yoktu.

    KAPSAM KILITLI — DORT dizin, genisletme YOK (ADR_H16_UYGULAMA_KISITI.md
    §4.2; `arsiv/hafiza/` altindaki `v2/`, `.kilit`, politika yollari AYRI IS).
    Her dizin icin UC hal FAIL'dir: dizin degil · hic yok · proje disina kacis.
    Kacis olcutu `kok_disina_mi` — `yol_on_kontrol`'un kendi kacis yardimcisiyla
    AYNI fonksiyon (B-2/B-3 TEK TANIM ilkesi, ikinci bir kacis tanimi YOK).

    `y.h` OZEL: "hic yok" VE "dizin degil" halleri H16'nin KAPSAMI DISINDA
    kalir, H6'da KALIR (`_kapi_govde`'deki erken cikis SOKULMEDI). GEREKCE
    DUZELTILDI (18 Agu 2026, H16-DUZELTME-BRIEF.md §3 — KALEM C): erken cikis
    bir altin kume kaydini korumak icin degil, YAPISAL SINIR oldugu icin
    kalir — H16 bu erken cikistan SADECE SONRA cagrilir, yani buraya
    ulastiginda y.h zaten `os.path.isdir()==True`dir; "dizin degil"/"yok"
    halleri DOGAL olarak asagidaki dongude hic ateslenmez (ozel durum
    YAZILMAZ). Pratikte y.h icin olculen TEK hal KACIS'tir (`y9_h_kacis`,
    §4.4: bugun exit 3, artik exit 1). Bu sinir M-Y7 ile sinanir.

    KALEM C AYRICA: `_kapi_govde`'deki H6 erken cikis mesaji artik "YOK" ile
    "DIZIN DEGIL"i AYIRT EDER (biri "olustur" ister, digeri "tasi/sil") —
    ETIKET [H6] KALIR, H16'ya TASINMAZ. TEK `fail()` cagrisi (kosullu metin)
    BILINCLI: sabotaj.py fail() cagri YERLERINI AST ile SAYAR (statik sayim);
    iki ayri cagri kapsam envanterini 64 -> 65'e cikarirdi (kabul olcutu (i):
    "DEGISMEMELI").

    TEMIZDE HICBIR SATIR BASMAZ — H1/H3/H4/H6/H7 emsali (tasarim §4.2).
    ADDITIVE: cagrildigi yer (`_kapi_govde`, H6 erken cikisindan SONRA)
    SIRAYI bozmaz; M-Y7 bu sirayi mutantla sinar.
    """
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    for ad, d in (("kararlar", y.kararlar), ("gunluk", y.gunluk),
                  ("gunluk_ars", y.gunluk_ars), ("h", y.h)):
        if not os.path.lexists(d):
            fail("H16", "%s YOK: %s" % (ad, d))
        elif not os.path.isdir(d):
            fail("H16", "%s DIZIN DEGIL: %s" % (ad, d))
        elif kok_disina_mi(y.kok, d):
            fail("H16", "%s PROJE DISINA BAGLI: %s -> %s" % (ad, d, os.path.realpath(d)))


def _kapi_h17(F, N, O, y):
    """H17 DERLEME HEDEFI (besli-paket/IS_EMRI_GUNCEL_DURUM_KAPISI.md, 8 Eyl
    2026, Onur kilidi "Kapi her zaman bulgu versin").

    OLCULDU (Momentum kopyasi, DENEME KAPANIS OLCUMU): dort gercek `not`
    exit 0 verdi, `derle` de exit 0 verip "DERLENDI: 0 fragman islendi"
    dedi — hicbiri canli deftere GIRMEDI (`## GUNCEL DURUM` bolumu YOKTU,
    `derle` hedef bulamayinca fragmani sessizce ATLAR). Ardindan `kapi`
    "SONUC: YESIL — olculen her sey gecti" dedi. Aracin var olma sebebi
    kayit tutmak; bu kosumda kayit tutulmadi ve HICBIR kapi bunu gormedi.

    `devral` DEGISTIRILMEDI (KALEM 1, 6 Eyl 2026 kilidi: "diskteki gercek
    ustundur" — devral canliya kendi basligini zorla YAZMAZ; Momentum'un
    `zorunlu_bolumler`i devral aninda MEVCUT basliklardan turetildigi icin
    `## GUNCEL DURUM`u icermiyordu, H3 de bu yuzden onu HIC anmiyordu). Bu
    kapi H3'ten BAGIMSIZDIR ve KOSULSUZDUR: rc'nin zorunlu_bolumler listesine
    BAKMAZ — `## GUNCEL DURUM`, `not`/`derle` dongusunun CALISMA ONKOSULUDUR,
    ic karar (H3 gibi) degil yapisal bir GEREKSINIMDIR.

    HER KOSUMDA calisir — fragman olsun olmasin, henuz hic not yazilmamis
    taze bir kurulumda BILE (KABUL OLCUTU 3): o bolum olmadan dongu hic
    BASLAYAMAZ, kullanicinin ilk notu yazmasini beklemeye gerek yok.
    Bolum VARKEN hicbir sey basmaz (yanlis pozitif yok)."""
    fail = lambda k, m: F.append("[%s] %s" % (k, m))
    if not any(bas_eslesir(s, "## GUNCEL DURUM") for s in satirlar(y.canli) if s.startswith("#")):
        # KALEM 2 (besli-paket/IS_EMRI_BOLUM_KUR.md, 13 Eyl 2026): CIKIS YOLU
        # ADIYLA gosterilir (elle "basligi ekle" DEGIL — komut VAR artik).
        fail("H17", "`## GUNCEL DURUM` bolumu YOK — `not`/`derle` dongusu "
                    "calisamaz; yazilan fragmanlar canliya GIRMEZ. "
                    "CIKIS YOLU: python hafiza.py bolum-kur --kok=\"%s\"" % y.kok)


# ---------------------------------------------------------------- H18 SATIR ATFI KAYMASI
# KALEM K-SATIR (besli-paket/IS_EMRI_KSATIR_KARARYOLU.md, 5 Eki 2026, Onur kilidi
# "satir kaymasi IS EMRINE"). OLCULDU (Momentum kopyasi): canli defterde "`SENKRON_SUNUCU_URL`
# = `main.dart:25`" yaziyordu; L25 bugun bir import, tanim L31-32. Defter ile kod AYRISMISTI ve
# HICBIR kapi bunu gormedi. H18 yalniz SATIR KAYMASINI olcer; icerik bayatligini OLCMEZ (A/B
# tazelik adaylari Momentum'da isabet 0/3 ve 1/6 cikti ve KESILDI — README bilinen sinirlar).
# H14'un `haric` kumesiyle AYNI (iki tanim ayrisamaz: faz0/atif_kaymasi_mutanti.py ESITLIGI sinar).
_ATIF_HARIC = {".git", "node_modules", "__pycache__", ".venv", "arsiv", "gunluk", "dist", "build"}
_ATIF_MADDE = re.compile(r"^(\d+)\. ")
_ATIF_BT = re.compile(r"`([^`\n]+)`")
_ATIF_YOL = re.compile(r"([\w./\\-]+):(\d+)(?:-(\d+))?")
_ATIF_TANIM = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
_ATIF_DOSYA_TAVAN = 8 * 1024 * 1024
_ATIF_LISTE_TAVAN = 20


def _atif_maddeler(L):
    """[(madde_no, [satirlar], [satir indeksleri])] — MADDE = numarali satir (`N. ...`) + onu izleyen 4-bosluk girintili devam
    satirlari; bos ya da girintisiz satir maddeyi KAPATIR. `_atif_cikar` (H18) ve H20 AYNI kurali okur (tek tanim). Saf fonksiyon."""
    maddeler, acik = [], None
    for i, s in enumerate(L):
        m = _ATIF_MADDE.match(s)
        if m:
            acik = (int(m.group(1)), [s], [i])
            maddeler.append(acik)
        elif acik and s.startswith("    "):
            acik[1].append(s)
            acik[2].append(i)
        else:
            acik = None
    return maddeler


def _atif_cikar(L):
    """[(madde_no, atif_metni, yol, bas, son, tanimlayicilar)] — canli satirlarindan, SIRALI.

    MADDE = numarali satir (`N. ...`) + onu izleyen 4-bosluk girintili devam satirlari; bos ya da
    girintisiz satir maddeyi KAPATIR (ayni numarali iki liste birbirini EZMEZ). ATIF = maddedeki
    backtick'li, TAMAMI `yol:N` ya da `yol:N-M` olan belirtec. TANIMLAYICI = ayni maddedeki
    backtick'li, TAMAMI `[A-Za-z_][A-Za-z0-9_]{3,}` olan belirtec. Kod citi icindeki maddeler
    AYIRT EDILMEZ (README bilinen sinir). Saf fonksiyon: disk/surec yok."""
    out = []
    for no, sat, _ix in _atif_maddeler(L):
        tok = [t.strip() for t in _ATIF_BT.findall("\n".join(sat))]
        tan = tuple(sorted({t for t in tok if _ATIF_TANIM.fullmatch(t)}))
        for t in tok:
            m = _ATIF_YOL.fullmatch(t)
            if m:
                bas = int(m.group(2))
                out.append((no, t, m.group(1), bas, int(m.group(3) or bas), tan))
    return out


def _atif_indeks(kok):
    """{taban_ad: [koke gore '/' yollari]} — H14'un `haric` kumesiyle os.walk; GIT'SIZ, SIRALI."""
    idx = {}
    for r0, d0, f0 in os.walk(kok):
        d0[:] = sorted(d for d in d0 if d not in _ATIF_HARIC)
        for f in sorted(f0):
            idx.setdefault(f, []).append(_rel(os.path.join(r0, f), kok))
    return idx


def _atif_coz(idx, yol):
    """Atifin yolu -> eslesen dosyalar (kok-goreli yolun SONEKI: `a/b.py` ve `b.py` ikisi de olur)."""
    yol = yol.replace("\\", "/")
    while yol.startswith("./"):
        yol = yol[2:]
    return [f for f in idx.get(yol.rsplit("/", 1)[-1], []) if f == yol or f.endswith("/" + yol)]


def _atif_satirlar(kok, rel, onbellek):
    """(satirlar, None) ya da (None, sebep). Duzenli dosya + <=8 MB; UTF-8 hatasi ATILMAZ (replace)."""
    if rel in onbellek:
        return onbellek[rel]
    p = os.path.join(kok, *rel.split("/"))
    sonuc = (None, "OKUNAMADI")
    if duzenli_dosya(p):
        try:
            if os.path.getsize(p) > _ATIF_DOSYA_TAVAN:
                sonuc = (None, "BUYUK_DOSYA")
            else:
                with open(p, "rb") as f:
                    sat = f.read().decode("utf-8", "replace").split("\n")
                sonuc = (sat[:-1] if sat[-1] == "" else sat, None)
        except OSError:
            sonuc = (None, "OKUNAMADI")
    onbellek[rel] = sonuc
    return sonuc


def _atif_hukum(sat, bas, son, tanimlar):
    """('TUTUYOR', None) | ('KAYMA', 'yer,yer') | ('OLCULEMEDI', sebep).  bas..son 1-tabanli, kapsayici.

    TUTUYOR: [bas-2, son+2] penceresinde maddedeki tanimlayicilardan BIRI var. KAYMA: pencerede yok
    ama dosyada baska satirda var (ilk 5 satir basilir). Dosyada HIC yoksa ESLESTIRME kurulamaz
    (atif baska bir seyi anlatiyor olabilir) -> OLCULEMEDI, 'bayat' denmez."""
    if bas < 1 or son < bas or son > len(sat):
        return "OLCULEMEDI", "SATIR_DISI"
    desen = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(t) for t in tanimlar))
    if any(desen.search(s) for s in sat[max(0, bas - 3):son + 2]):
        return "TUTUYOR", None
    yer = [i for i, s in enumerate(sat, 1) if desen.search(s)]
    if not yer:
        return "OLCULEMEDI", "DOSYADA_YOK"
    return "KAYMA", ",".join(str(i) for i in yer[:5]) + (",…" if len(yer) > 5 else "")


def _atif_tek(kok, idx, onbellek, yol, bas, son, tanimlar):
    """Tek atif icin hukum — OLCULEMEDI sebepleri: DOSYA_YOK · DOSYA_COK · TANIMLAYICI_YOK ·
    OKUNAMADI · BUYUK_DOSYA · SATIR_DISI · DOSYADA_YOK."""
    aday = _atif_coz(idx, yol)
    if len(aday) != 1:
        return "OLCULEMEDI", "DOSYA_YOK" if not aday else "DOSYA_COK"
    if not tanimlar:
        return "OLCULEMEDI", "TANIMLAYICI_YOK"
    sat, sebep = _atif_satirlar(kok, aday[0], onbellek)
    if sat is None:
        return "OLCULEMEDI", sebep
    return _atif_hukum(sat, bas, son, tanimlar)


def _atif_tara(kok, L):
    """(atif_sayisi, ['md.29: main.dart:25 -> 28,32'], {sebep: sayi}) — `kapi` (H18, diskteki canli) ve
    `derle` (yazacagi YENI canli) AYNI fonksiyonu okur (tek tanim). Dosya agaci YALNIZ atif varsa
    gezilir; git'e SORULMAZ; ayni disk durumunda ayni cikti (agac ve satirlar sirali)."""
    atiflar = _atif_cikar(L)
    if not atiflar:
        return 0, [], {}
    idx, onbellek = _atif_indeks(kok), {}
    kayma, olc = [], {}
    for no, t, yol, bas, son, tan in atiflar:
        h, ay = _atif_tek(kok, idx, onbellek, yol, bas, son, tan)
        if h == "KAYMA":
            kayma.append("md.%d: %s -> %s" % (no, t, ay))
        elif h == "OLCULEMEDI":
            olc[ay] = olc.get(ay, 0) + 1
    return len(atiflar), kayma, olc


def _kapi_h18(N, kok, y):
    """H18 SATIR ATFI KAYMASI (besli-paket/IS_EMRI_KSATIR_KARARYOLU.md, 5 Eki 2026).

    Canli defterin numarali maddelerindeki backtick'li `yol:N` atfi, ayni maddedeki backtick'li bir
    tanimlayiciyi N±2 penceresinde TASIMIYORSA ve o tanimlayici dosyada baska satirda VARSA KAYMA'dir.
    UYARIDIR: yalniz N kanalina yazar — `fail` YOK, cikis kodu DEGISMEZ (hicbir bayrakla da; O'ya
    da yazilmaz, `--kapsam-zorla` cikisini etkilemez). Cozulemeyen/olculemeyen atif SAYILIR ve
    sebep sinifiyla BASILIR (gizlenmez). Atif HIC yoksa hicbir satir basmaz (altin cikti BIREBIR).
    KAPSAM: yalniz `canli`. Kural evi, arsiv, HAFIZA_*.md KAPSAM DISI. Icerik bayatligini OLCMEZ."""
    _kapi_isaretci(N, y)                        # K-ISARET (H19): ayni N kanali, ayni uyari dili
    n, kayma, olc = _atif_tara(kok, satirlar(y.canli))
    if not n:
        return
    sebep = ""
    if olc:
        sebep = " [%s]" % ", ".join("%s:%d" % (k, v) for k, v in sorted(olc.items()))
    N.append("H18: %d atif · %d KAYMA · %d OLCULEMEDI%s" % (n, len(kayma), sum(olc.values()), sebep))
    for k in kayma[:_ATIF_LISTE_TAVAN]:
        N.append("H18: KAYMA " + k)
    if len(kayma) > _ATIF_LISTE_TAVAN:
        N.append("H18: … +%d KAYMA daha (ekranda kirpildi, HEPSI sayildi)"
                 % (len(kayma) - _ATIF_LISTE_TAVAN))


# ---------------------------------------------------------------- MOTOR BLOKLARI (derle)
# K-SATIR (besli-paket/IS_EMRI_KSATIR_KARARYOLU.md): `kapi` ciktisi okuyana ULASMAZ (Momentum kor
# okumasinda H kolu yalniz DURUM.md'yi okudu) — sinyal DEFTERDE de olmali. `derle`, canliya motorun
# KENDI blogunu (`sahip="hafiza-kur"`) yazar. Blok, mevcut muhasebe yolundan gecer (yeni kapi/istisna
# YOK): ilk yazim `_canli_ekle_beyan`, degisim/kaldirma `_arsive_tasi` (log-compaction), yeni konu
# `KONULAR.md` + zincir halkasi. SAHIPLIK (is emri KISIT 2): ayni konuda `sahip="hafiza-kur"` OLMAYAN
# (proje'ye ait ya da sahipsiz) bir blok varsa motor ONA TEK KARAKTER YAZMAZ ve ikinci blok acmaz.
_ATIF_KONU = "atif-kaymasi"
_ATIF_KONU_ACIKLAMA = "motorun urettigi satir atfi kaymasi listesi (H18; derle yazar, elle duzenleme)"


def _motor_blok_bul(L, konu):
    """None (yok) | 'BOZUK' (kapanmamis / ic ice) | (bas_idx, son_idx, oznitelikler). Kod-disi tarama;
    `cmd_derle`nin kendi arama kuraliyla AYNI: kapanis, ARADA baska bir blok acilmadan gelmeli."""
    kod = kod_disi(L)
    for k, s in enumerate(kod):
        m = BLOK_BAS.search(s)
        if m and oznitelik_coz(m.group(1)).get("konu") == konu:
            j = k + 1
            while j < len(L) and not BLOK_SON.search(kod[j]) and not BLOK_BAS.search(kod[j]):
                j += 1
            if j >= len(L) or BLOK_BAS.search(kod[j]):
                return "BOZUK"
            return k, j, oznitelik_coz(m.group(1))
    return None


def _motor_blok_suz(rc, govde):
    """H7 KORUMASI: kalici-kural isareti tasiyan satir kapiyi (`kalici kural yanlis evde`) KIRMIZI
    yakardi ve motor KENDI ciktisini reddettirmis olurdu (derle'nin '## ' indirme dersiyle ayni
    sinif). Proje metninden (madde no, dosya adi, baslik) gelen o satirlar GOSTERILMEZ — SAYISI yazilir."""
    ok = [s for s in govde if not kural_isareti_var(s, rc["kural_isaretleri"])]
    if len(ok) < len(govde):
        sat = "- (%d satir gosterilmedi)" % (len(govde) - len(ok))
        if not kural_isareti_var(sat, rc["kural_isaretleri"]):
            ok.append(sat)
    return ok


def _konu_kaydet(y, konu, aciklama):
    """KONULAR.md'ye satir + zincir halkasi (`not --yeni-konu` ile AYNI beyan: politika dosyasi
    zincir yukunde; halkasiz ekleme H0 'defter MUHURSUZ degismis' derdi)."""
    yaz(y.konular, oku(y.konular).rstrip("\n") + "\n| %s | %s |\n" % (konu, aciklama))
    zincir_halka(y, "KONU", "konu sozluge eklendi: %s — %s" % (konu, aciklama[:80]))


def _motor_blok_yeri(L, baslik_yok_ust):
    """Yeni blogun girecegi satir indeksi: `## GUNCEL DURUM` basliginin HEMEN ALTI (fragman
    bloklariyla AYNI yer; derle'nin kurulu oldugu bolum). Baslik yoksa ve `baslik_yok_ust` ise (devral,
    bolum-kur'dan ONCE) ilk `# ` baslik satiri ve ona bitisik `>` satirlarindan SONRA; aksi halde None."""
    i = _bolum_araligi(L, "## GUNCEL DURUM")[0]
    if i is not None:
        return i + 1
    if not baslik_yok_ust:
        return None
    k = 1 if (L and L[0].startswith("# ")) else 0
    while k < len(L) and L[k].startswith(">"):
        k += 1
    return k


def _motor_blok_ayni(L, bul, govde):
    """Mevcut blogun GOVDESI (acilis/kapanis satirlari ve `guncel` damgasi HARIC) `govde` ile ayni mi?"""
    return [norm(s) for s in L[bul[0] + 1:bul[1]]] == [norm(s) for s in govde]


def _motor_blok_kuralli(rc, L, bul):
    """Mevcut blok kalici-kural isareti tasiyor mu? Tasiyorsa arsive TASINMAZ (`cmd_derle`nin
    sikistirmasiyla AYNI koruma: kalici kural tasinamaz)."""
    return any(kural_isareti_var(s, rc["kural_isaretleri"]) for s in L[bul[0]:bul[1] + 1])


def _motor_blok_beyan(y, ertele, eklenen, L, bul, yeni, konu, aciklama):
    """Muhasebe (yazimdan SONRA uygulanir): eski blok -> `_arsive_tasi` (log-compaction), yeni satirlar ->
    `_canli_ekle_beyan` (cagiranin `eklenen` listesi), yeni konu -> KONULAR.md + zincir halkasi."""
    if bul:
        ertele.append((_arsive_tasi, (L[bul[0]:bul[1] + 1],
                                      "konu '%s' %s — onceki blok emekli (log-compaction)"
                                      % (konu, "guncellendi" if yeni else "kaldirildi"))))
    eklenen.extend(yeni)
    if yeni and os.path.isfile(y.konular) and not re.search(
            r"^\|\s*%s\s*\|" % re.escape(konu), oku(y.konular), re.M):
        ertele.append((_konu_kaydet, (konu, aciklama)))


def _motor_blogu_esitle(y, rc, L, ertele, eklenen, konu, aciklama, govde, baslik_yok_ust=False, not_ek="sahip=hafiza-kur"):
    """`govde` None ise blok OLMAMALI, liste ise blok BU govdeyle OLMALI -> yeni `L`. Icerik AYNIYSA
    hicbir sey degismez (blok ve `guncel` damgasi oldugu gibi: ayni disk durumunda derle tekrari
    arsive satir YAZMAZ). `ertele` None ise (devral: ilk yazim, cipa'dan ONCE) beyan/arsiv yazilmaz."""
    bul = _motor_blok_bul(L, konu)
    if bul == "BOZUK" or (bul and bul[2].get("sahip") != "hafiza-kur"):
        return L
    govde = None if govde is None else _motor_blok_suz(rc, govde)
    if bul and govde is not None and _motor_blok_ayni(L, bul, govde):
        return L
    if bul and _motor_blok_kuralli(rc, L, bul):
        print("ATLANDI (konu '%s' blogunda KALICI KURAL isareti var): motor blogu degistirilmedi" % konu)
        return L
    yeni = [] if govde is None else (['<!-- blok konu="%s" guncel="%s" kaynak="-" sahip="hafiza-kur" -->'
                                      % (konu, bugun())] + govde + ["<!-- /blok -->"])
    i = _motor_blok_yeri(L, baslik_yok_ust)
    if not bul and (not yeni or i is None):
        return L
    if ertele is not None:
        _motor_blok_beyan(y, ertele, eklenen, L, bul, yeni, konu, aciklama)
    L = (L[:bul[0]] + yeni + L[bul[1] + 1:]) if bul else (L[:i] + [""] + yeni + L[i:])
    print("  NOT: '%s' blogu %s (motor, %s)"
          % (konu, ("guncellendi" if yeni else "kaldirildi") if bul else "eklendi", not_ek))
    return L


def _atif_blok_govdesi(kayma):
    """KAYMA yoksa None: blok YAZILMAZ (bos blok gurultusu yok), onceki derle'den kalma blok varsa kaldirilir."""
    if not kayma:
        return None
    g = ["> Motor (derle, H18) uretti: asagidaki maddelerde satir atfi (yol:N) KAYMIS olabilir — atiftaki "
         "satirda maddenin tanimlayicisi yok, dosyanin baska yerinde var. Icerik bayatligini OLCMEZ."]
    g += ["- " + k for k in kayma[:_ATIF_LISTE_TAVAN]]
    if len(kayma) > _ATIF_LISTE_TAVAN:
        g.append("- … +%d KAYMA daha (listelenmedi; hepsi kapi H18 ciktisinda)" % (len(kayma) - _ATIF_LISTE_TAVAN))
    return g


_ACILIS_KONU = "acilis-protokolu"
_ACILIS_ESKI = "3. `git status` temiz mi bak."
_ACILIS_YENI = "3. `git --no-optional-locks status --porcelain` temiz mi bak."


def _acilis_satir_goc(y, rc, L, ertele, eklenen):
    """ESKI KURULUM GOCU (besli-paket/IS_EMRI_ACILIS_SATIR_GOCU.md, Onur kilidi sik A, 23 Eki 2026): eski motorla kurulmus projenin
    `acilis-protokolu` blogundaki BIREBIR `3. `git status` temiz mi bak.` satiri (kalici `.git/index.lock` mayini) yeni lafza cevrilir; baska HICBIR
    satira dokunulmaz. Muhasebe `_motor_blogu_esitle` yolundan (eski blok arsive, `guncel` damgasi, tek NOT satiri). Tetik: blok VAR ve eski satiri
    tasiyor, YA DA yeni satiri tasiyor ve kalici-kural isareti YOK (ikinci `derle` ayni-icerik kisa devresine duser: BYTE yazmaz). `sahip`, BOZUK ve
    KALICI KURAL sureceri `_motor_blogu_esitle`dedir. `kur`/`devral` goc YAPMAZ (devral'da canli varsa dokunmama sozlesmesi)."""
    bul = _motor_blok_bul(L, _ACILIS_KONU)
    if not bul or bul == "BOZUK":
        return L
    mevcut = L[bul[0] + 1:bul[1]]
    eskili = _ACILIS_ESKI in mevcut
    if not (eskili or (_ACILIS_YENI in mevcut and not _motor_blok_kuralli(rc, L, bul))):
        return L
    govde = [_ACILIS_YENI if s == _ACILIS_ESKI else s for s in mevcut]
    return _motor_blogu_esitle(y, rc, L, ertele, eklenen, _ACILIS_KONU, "", govde,
                               not_ek="tek satir: git status -> --no-optional-locks")


def _derle_motor_bloklari(y, rc, L, ertele, eklenen):
    """`cmd_derle`nin TEK cagri noktasi (dal eklemez: `cmd_derle` CC'si degismez). Iki motor blogu:
    `atif-kaymasi` (K-SATIR) ve — `.hafizarc`ta `karar_dizini` KAYITLIYSA — `karar-kaynagi` (K-YOL)."""
    _karar_kesfi(y, rc, ertele)                 # K-GECIS: anahtar HIC yoksa bir kez kesfet (yoksa dokunma)
    L = _acilis_satir_goc(y, rc, L, ertele, eklenen)   # eski kurulum gocu: tek satir (sik A)
    _n, kayma, _olc = _atif_tara(y.kok, L)
    L = _motor_blogu_esitle(y, rc, L, ertele, eklenen, _ATIF_KONU, _ATIF_KONU_ACIKLAMA,
                            _atif_blok_govdesi(kayma))
    kd = _karar_dizini_rc(rc)
    govde = _karar_blok_govdesi(y, kd, rc["kural_isaretleri"])
    if govde is not None:
        _karar_sinif_yaz()
        L = _motor_blogu_esitle(y, rc, L, ertele, eklenen, _KARAR_KONU, _KARAR_KONU_ACIKLAMA, govde)
    elif not kd:
        # karar dizini YOK ve kaynak da kalmadi (kok desenli dosyalar silindi/arsivlendi): motor blogu diskle ayni kalir = KALKAR
        L = _motor_blogu_esitle(y, rc, L, ertele, eklenen, _KARAR_KONU, _KARAR_KONU_ACIKLAMA, None)
    return L


# ---------------------------------------------------------------- K-YOL (devral karar dizini)
# KALEM K-YOL (besli-paket/IS_EMRI_KSATIR_KARARYOLU.md, 5 Eki 2026, Onur kilidi "devral ADR yolunu
# tasir"). OLCULDU (Momentum): `docs/ADR/` dolu, DURUM.md'de ADR atfi 0, kor okumada KARAR sorulari 0/4.
# `devral`, projenin MEVCUT karar dizinini bulur; canliya YOL tasiyan bir blok yazar (`sahip="hafiza-kur"`,
# konu `karar-kaynagi`: dizin + dosya sayisi + dosya ADLARI + baslik). Dosyalara DOKUNULMAZ, tasinmaz,
# kopyalanmaz. Yol `.hafizarc`ta `karar_dizini` anahtarina yazilir (DEVIR halkasindan ONCE: politika
# dosyasi); `derle` blogu her fragman-isleyen kosuda DISKTEN yeniden uretir. Motorun kendi `kararlar/`i
# de varsa ikisi de listelenir; hangisinin otorite oldugunu motor KARARLASTIRMAZ. Blok satirlari
# backtick'siz (H4 aday saymaz) ve `kararlar/` + rakam kalibi tasimaz (H11 canli-link kontrolu).
_KARAR_ADAYLARI = ("docs/ADR", "docs/adr", "docs/decisions", "adr", "doc/adr")
_KARAR_AD = re.compile(r"^(?:\d{4}-.+|ADR-.+)\.md$", re.I)
_KARAR_KONU = "karar-kaynagi"
_KARAR_KONU_ACIKLAMA = "projenin kendi karar dizini (devral buldu; derle diskten yeniden uretir, elle duzenleme)"
_KARAR_LISTE_TAVAN = 40


def _karar_dizin_coz(kok, aday):
    """'docs/ADR' -> diskteki GERCEK yazimiyla kok-goreli yol ('Docs/Adr' olabilir) ya da None. Her bilesen
    BUYUK/KUCUK HARF DUYARSIZ aranir ve `os.listdir` adlari karsilastirilir (Windows/macOS'ta `isdir`
    zaten duyarsiz, Linux'ta duyarli: tek davranis); birden cok yazim varsa SIRALI ilki."""
    yol, out = kok, []
    for parca in aday.split("/"):
        try:
            ad = sorted(x for x in os.listdir(yol)
                        if x.lower() == parca.lower() and os.path.isdir(os.path.join(yol, x)))
        except OSError:
            return None
        if not ad:
            return None
        yol = os.path.join(yol, ad[0])
        out.append(ad[0])
    return "/".join(out)


def _karar_adlari(kok, rel):
    """Dizindeki ADR desenli (`NNNN-*.md` / `ADR-*.md`, harf duyarsiz) DUZENLI dosya adlari, SIRALI.
    `.gitkeep`, `README.md`, alt dizinler sayilmaz."""
    d = os.path.join(kok, *rel.split("/"))
    try:
        ad = [x for x in os.listdir(d) if _KARAR_AD.match(x) and duzenli_dosya(os.path.join(d, x))]
    except OSError:
        return []
    return sorted(ad, key=lambda x: (x.lower(), x))


def _karar_dizinleri(kok):
    """([(rel, [adlar])], [atlanan]) — ADR desenli >=1 dosya tasiyan adaylar, ADAY SIRASIYLA, tekil (ayni
    dizin iki adayla bulunmaz). Proje DISINA bagli (symlink/junction) dizin OKUNMAZ (disaridan okuma
    YASAK) ama SESSIZCE de dusmez: `atlanan` listesine girer ve ozet satirinda gorunur."""
    out, gorulen, atlanan = [], set(), []
    for aday in _KARAR_ADAYLARI:
        rel = _karar_dizin_coz(kok, aday)
        if rel is None or rel.lower() in gorulen:
            continue
        gorulen.add(rel.lower())
        adlar = _karar_adlari(kok, rel)
        if not adlar:
            continue
        if kok_disina_mi(kok, os.path.join(kok, *rel.split("/"))):
            atlanan.append(rel)
            continue
        out.append((rel, adlar))
    return out, atlanan


def _karar_ilk(kok):
    """TEK keşif noktası (`devral` ozeti ve `derle` gecisi AYNI fonksiyonu okur — K-GECIS: ikinci kopya YOK):
    (rel, adlar, ek) — secilen ILK aday (`rel` '' = bulunamadi) ve ozet eki (' · baska aday: ..' + ' · ATLANDI ..')."""
    bulunan, atlanan = _karar_dizinleri(kok)
    atla = "".join(" · ATLANDI (proje DISINA bagli, okunmadi): %s" % r for r in atlanan)
    if not bulunan:
        return "", [], atla
    rel, adlar = bulunan[0]
    return rel, adlar, "".join(" · baska aday: %s" % r for r, _ in bulunan[1:]) + atla


def devir_karar_ozeti(kok):
    """Devral ozet satiri (`--kesif` ve yazan yol AYNI metni basar) -> secilen dizin ya da ''.
    Satir rol desenlerine (`canli : ...`) UYMAZ; yol kok-goreli ve sirali: iki havuzda ayni cikti."""
    rel, adlar, ek = _karar_ilk(kok)
    if not rel:
        print("  karar dizini      : bulunamadi (aranan: %s)%s" % (", ".join(_KARAR_ADAYLARI), ek))
        return ""
    print("  karar dizini      : %s (%d dosya)%s" % (rel, len(adlar), ek))
    return rel


# KALEM K-GECIS (besli-paket/IS_EMRI_ADRDURUM_GECIS_ISARETCI.md, 6 Eki 2026, Onur kilidi). OLCULDU (kurulu
# Momentum): `devral` exit 2 `.hafizarc ZATEN VAR` => mevcut kurulumlar `karar-kaynagi` hic alamiyordu. `derle`,
# `.hafizarc`ta `karar_dizini` ANAHTARI HIC YOKSA (`""` bilincli bos DEGERDIR, dokunulmaz) `_karar_ilk`i BIR KEZ
# kosar ve sonucu (bulunamazsa `""`) yazar + beyan eder; sonraki derle'de anahtar var => tarama YOK (determinizm,
# gurultu yok). Yazim `ertele` ile canli `yaz()` BASARILI olduktan SONRA ve DERLE halkasindan ONCE yapilir
# (`.hafizarc` politika dosyasi zincir yukundedir: halkasiz degisim H0 'MUHURSUZ' derdi). Mevcut baytlara
# DOKUNULMAZ: anahtar nesnenin SONUNA eklenir (yeniden bicimleme/yeniden siralama yok).
def _karar_rc_yaz(y, rel, adet, ek):
    p = os.path.join(y.kok, RC_AD)
    t = oku(p)
    son = t.rstrip().rfind("}")
    once = t[:son].rstrip()
    yaz(p, "%s%s\n  \"karar_dizini\": %s\n%s"
        % (once, "" if once.endswith("{") else ",", json.dumps(rel, ensure_ascii=False), t[son:]))
    if rel:
        print("KARAR DIZINI KESFEDILDI: %s (%d)%s — .hafizarc'a yazildi" % (rel, adet, ek))
    else:
        print("KARAR DIZINI YOK (aranan: %s)%s — .hafizarc'a \"karar_dizini\": \"\" yazildi "
              "(bir daha aranmaz)" % (", ".join(_KARAR_ADAYLARI), ek))


def _karar_kesfi(y, rc, ertele):
    """`rc`ye `karar_dizini` anahtari YOKSA keşfi kosar (bellekte `rc`ye isler: ayni derle blogu yazabilsin) ve diske
    yazimi `ertele` basina koyar; anahtar VARSA (`""` dahil) hicbir sey yapmaz."""
    if "karar_dizini" in rc:
        return
    rel, adlar, ek = _karar_ilk(y.kok)
    rc["karar_dizini"] = rel
    ertele.insert(0, (_karar_rc_yaz, (rel, len(adlar), ek)))


def _devral_karar_rc(rel):
    """`.hafizarc` kaydi: ADR'siz projede BOS sozluk (`.hafizarc` BAYT-BAYT eskisi)."""
    return {"karar_dizini": rel} if rel else {}


def _karar_dizini_rc(rc):
    """`.hafizarc`taki `karar_dizini` (gecerliyse) ya da ''. Mutlak yol, '..', surucu harfi, NUL REDDEDILIR
    (rc_oku bilinmeyen anahtari dogrulamaz; dogrulama BURADA)."""
    v = rc.get("karar_dizini")
    if not isinstance(v, str) or not v.strip() or "\x00" in v:
        return ""
    if v.startswith("/") or ".." in v.split("/") or (len(v) > 1 and v[1] == ":"):
        return ""
    return v.strip().strip("/")


def _karar_baslik(p):
    """' — baslik' (dosyanin ilk `# ` satiri, <=80 kr) ya da ''. UTF-8 hatasi ATILMAZ (replace); H4/H11
    desenlerini tetikleyecek karakterler (backtick, `](`) etkisizlestirilir."""
    try:
        with open(p, "rb") as f:
            satir = f.read(65536).decode("utf-8", "replace").lstrip("\ufeff").split("\n")[:60]
    except OSError:
        return ""
    for s in satir:
        m = re.match(r"^#\s+(\S.*)$", s.rstrip("\r"))
        if m:
            t = unicodedata.normalize("NFC", m.group(1)).replace("`", "'").replace("](", "] (")
            t = re.sub(r"\s+", " ", t).strip()[:80].rstrip()
            return (" — " + t) if t else ""
    return ""


# KALEM K-DURUM (besli-paket/IS_EMRI_ADRDURUM_GECIS_ISARETCI.md, 6 Eki 2026, Onur kilidi). OLCULDU (Momentum kor
# okuma R1, iki tekrar YANLIS): blok TASLAK bir ADR'ye (`Durum: TASLAK v6 — KILITLI DEGIL`) kilitli olanlarla AYNI
# agirlikta yol veriyordu; okuyucu taslagi karar sandi. Motor durumu YORUMLAMAZ, siralamaz, otorite SECMEZ: yalniz
# dosyanin KENDI beyanini tasir. Anahtar ilk 30 satirda `Durum`/`Status` (harf duyarsiz; satir basi `-`/`*`/`>`/`**`
# suslerinden bagimsiz) ya da on-bilgide `durum:`/`status:`; yoksa `[durum: BEYANSIZ]` (sessiz bosluk YOK).
_KARAR_DURUM_ANAHTAR = re.compile(r"^[\s>*+\-]*(?:\*\*|__)?\s*(?:durum|status)\s*(?:\*\*|__)?\s*:(.*)$", re.I)
_KARAR_DURUM_PENCERE = 30
_KARAR_DURUM_TAVAN = 60


def _karar_ilk_satirlar(p):
    """Karar dosyasinin ILK 30 satiri (BOM atilmis; okunamayan dosya -> []). `_karar_durum` (`Durum`) ve `_karar_konu`
    (`Konu`) AYNI pencereyi BU TEK yerden okur: pencere iki yerde ayri yazilirsa biri sessizce kayar."""
    try:
        with open(p, "rb") as f:
            return f.read(65536).decode("utf-8", "replace").lstrip("\ufeff").split("\n")[:_KARAR_DURUM_PENCERE]
    except OSError:
        return []


def _karar_durum(p):
    """' — [durum: DEGER]' — dosyanin ILK 30 satirindaki `Durum`/`Status` beyani (susler atilmis, <=60 kr,
    kirpilirsa `…` dahil <=60) ya da ' — [durum: BEYANSIZ]'. Okunamayan dosya da BEYANSIZ (sessiz bos yok).
    H4/H11 desenlerini tetikleyecek karakterler (backtick, `](`) etkisizlestirilir."""
    for s in _karar_ilk_satirlar(p):
        m = _KARAR_DURUM_ANAHTAR.match(s.rstrip("\r"))
        if not m:
            continue
        v = unicodedata.normalize("NFC", m.group(1)).replace("**", "").replace("__", "")
        v = re.sub(r"\s+", " ", v.replace("`", "'").replace("](", "] (")).strip(" *_")
        if v:
            if len(v) > _KARAR_DURUM_TAVAN:
                v = v[:_KARAR_DURUM_TAVAN - 1].rstrip() + "…"
            return " — [durum: %s]" % v
    return " — [durum: BEYANSIZ]"


# KALEM P1 (besli-paket/IS_EMRI_P1_TASLAK_KARAR_AYRIMI.md, 6 Eki 2026, Onur kilidi sik (a)). OLCULDU (Momentum kor
# okuma R1, iki tekrar YANLIS): durum etiketi okuyucuya ULASTI ama okuyucu taslagin icerigini yine karar diye aktardi.
# BILINCLI DONUS: K-DURUM "motor durumu YORUMLAMAZ" demisti; P1 durumu SINIFLAR. Gizlenemez kilmak icin (i) sinif SABIT
# bir sozlukten gelir (asagida; README'de AYNEN), (ii) her satir ham `[durum: ...]` metnini AYNEN tasimaya devam eder,
# sinif YALNIZ gorunen ham metinden turer (okuyucu motorun siniflamasini ham beyanla her zaman karsilastirabilir),
# (iii) suphede sinif ASLA GECERLI degildir (taslagin karar sanilmasi zararlidir; kilitlinin taslak sanilmasi UCUZ hatadir).
# Normallestirme: Turkce katlama (`I`->i degil `İ`->i, `ı`->i, s/g/u/o/c) lower()'dan ONCE (`"İ".lower()` = i + U+0307),
# sozcuk sinirli esleme (`red` != `kredi`). ONCELIK yukaridan asagi, ilk eslesen kazanir: GECERSIZ > TASLAK > GECERLI >
# SINIFLANAMADI (TASLAK GECERLI'nin USTUNDE: `TASLAK v6 - KILITLI DEGIL` ve `GOVDE YAZILDI - KILIT BEKLIYOR` "kilit" kokunu
# tasir ve ikisi de karar DEGIL). Sozluk disi beyan SINIFLANAMADI'dir; motor beyanin ANLAMINI olcmez.
_SINIF_SOZLUK = (
    ("GECERSIZ", ("superseded", "yerine gecildi", "yerine-gecildi", "deprecated", "rejected", "reddedildi", "red",
                  "iptal", "withdrawn", "obsolete")),
    ("TASLAK", ("taslak", "draft", "proposed", "onerildi", "oneri", "onerilen", "bekliyor", "bekleyen", "pending",
                "wip", "tartisma", "discussion", "inceleme", "review", "degil", "not accepted")),
    ("GECERLI", ("kabul", "accepted", "kilitli", "approved", "onaylandi", "final", "adopted", "yururlukte")),
)
_SINIF_DESEN = tuple((sinif, re.compile(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % "|".join(re.escape(t) for t in terimler)))
                     for sinif, terimler in _SINIF_SOZLUK)
_SINIF_KATLA = str.maketrans({"İ": "i", "ı": "i", "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g", "Ü": "u", "ü": "u",
                              "Ö": "o", "ö": "o", "Ç": "c", "ç": "c"})
_SINIF_DEGER = re.compile(r"\[durum: (.*)\]$")


def _karar_sinif(durum):
    """`_karar_durum` CIKTISI (' — [durum: DEGER]') -> GECERSIZ | TASLAK | GECERLI | SINIFLANAMADI. Saf: yalniz
    gorunen ham metne bakar; BEYANSIZ ve sozluk disi her sey SINIFLANAMADI (suphede GECERLI DEGIL)."""
    m = _SINIF_DEGER.search(durum)
    t = unicodedata.normalize("NFC", m.group(1) if m else "").translate(_SINIF_KATLA).lower()
    return next((sinif for sinif, desen in _SINIF_DESEN if desen.search(t)), "SINIFLANAMADI")


_KARAR_GRUPLAR = (
    ("GECERLI", "GECERLI KARARLAR (%d) - durum beyani kabul/kilitli:"),
    ("TASLAK", "KARAR DEGIL - TASLAK/BEKLEYEN (%d) - bu dosyalardaki secim YURURLUKTE DEGILDIR:"),
    ("GECERSIZ", "GECERSIZ (%d) - yerine gecildi/reddedildi:"),
    ("SINIFLANAMADI", "SINIFLANAMADI (%d) - durum yok ya da sozlukte yok; karar diye ALINTILAMA, dosyayi oku:"),
)
_KARAR_SINIF_SON = [None]           # son blok govdesinin sinif sayilari (derle/devral tek satir basar)


def _karar_gruplari(girdiler, ek=()):
    """[(satir, sinif)] -> (satirlar, {sinif: sayi}). DORT baslik HER ZAMAN basilir (sayiyla; `GECERLI (0)` dahil:
    'kilitli beyanli karar YOK' bilgisi ancak boyle gizlenemez olur). Tavan TOPLAMDIR: gruplar sabit sirada dolar
    (GECERLI once); kirpilan sayi GRUP BASINA yazilir. Grup ici sira girdi sirasi. `ek` (TERSINE DONUS K2: CAKISMA satirlari)
    GECERLI grubunun HEMEN ALTINA girer; tavana SAYILMAZ (cakisma bilgisi listeyle birlikte kirpilmaz)."""
    out, sayi, kalan = [], {}, _KARAR_LISTE_TAVAN
    for sinif, baslik in _KARAR_GRUPLAR:
        g = [s for s, c in girdiler if c == sinif]
        sayi[sinif] = len(g)
        out.append(baslik % len(g))
        out += g[:kalan]
        if len(g) > kalan:
            out.append("- … +%d dosya daha (listelenmedi; dizinde duruyor)" % (len(g) - kalan))
        kalan = max(0, kalan - len(g))
        if sinif == "GECERLI":
            out += list(ek)
    return out, sayi


# KALEM TD-K2 (besli-paket/IS_EMRI_TERSINE_DONUS.md, Onur kilidi 8 Ara 2026, AÇIK1 sik A). OLCULDU (tdproj/tdproj2): ayni konuda iki `kabul`
# (eskisi `yerine-gecildi` isaretsiz) iki yolda da GECERLI listeleniyor; H11 yalniz `yerine-gecen` cifti TUTARLILIGINI, H10 yalniz canli BLOK
# konusunu olcer. Motor otorite SECMEZ: yalniz "ikisi de GECERLI ve ayni konuda" bilgisini gizlenemez kilar. Konu anahtari `_karar_durum`
# kalibiyla AYNI esneklikte (ilk 30 satir; `konu:` on-bilgi, `**Konu:**`, `Konu:`, `Topic:`); karsilastirma `slug` ile. Konu alani OLMAYAN GECERLI
# karar cakismayi ELE VERMEZ: sessiz gecilmez, TEK `CAKISMA OLCULEMEDI` satiri sayiyi tasir. Blok VE `kapi` (H22, UYARI: yalniz N, exit DEGISMEZ) AYNI olcumu okur.
_KARAR_KONU_ANAHTAR = re.compile(r"^[\s>*+\-]*(?:\*\*|__)?\s*(?:konu|topic)\s*(?:\*\*|__)?\s*:(.*)$", re.I)
_KARAR_CAKISMA_DOSYA_TAVAN = 6


def _karar_konu(p):
    """Karar dosyasinin ILK 30 satirindaki `Konu`/`Topic` degerinin slug'i ya da ''. Okunamayan dosya konusuz sayilir."""
    for s in _karar_ilk_satirlar(p):
        m = _KARAR_KONU_ANAHTAR.match(s.rstrip("\r"))
        if m:
            k = slug(m.group(1).replace("**", "").replace("__", "").replace("`", "").strip(" *_"))
            if k:
                return k
    return ""


def _karar_cakismalari(y, kd):
    """-> ([(konu, [dosya adlari])] konu sirali, konusuz_sayi). Kaynak: `kd` (kayitli/bulunan karar dizini, proje DISINA bagli degilse) + `kararlar/`
    (`kur` projesi; `0000-DIZIN.md` ADR_AD'ye uymaz). YALNIZ sinifi GECERLI olanlar; ayni konuda >1 GECERLI cakisma ADAYIDIR."""
    yollar = []
    yol = os.path.join(y.kok, *kd.split("/")) if kd else ""
    if kd and os.path.isdir(yol) and not kok_disina_mi(y.kok, yol):
        yollar += [os.path.join(yol, ad) for ad in _karar_adlari(y.kok, kd)]
    yollar += [os.path.join(y.kararlar, k["dosya"]) for k in adr_listesi(y)]
    gruplar, konusuz = {}, 0
    for p in yollar:
        if _karar_sinif(_karar_durum(p)) != "GECERLI":
            continue
        k = _karar_konu(p)
        if k:
            gruplar.setdefault(k, []).append(os.path.basename(p))
        else:
            konusuz += 1
    return [(k, sorted(v, key=lambda x: (x.lower(), x))) for k, v in sorted(gruplar.items()) if len(v) > 1], konusuz


def _karar_cakisma_satirlari(cak, konusuz):
    """Blok ve `kapi` (H22) AYNI metni basar: [CAKISMA ADAYI ... (konu basina)] + [CAKISMA OLCULEMEDI ...]. Backtick YOK (H4), `kararlar/` yolu YOK (H11)."""
    out = []
    for k, dosyalar in cak:
        liste = ", ".join(dosyalar[:_KARAR_CAKISMA_DOSYA_TAVAN])
        if len(dosyalar) > _KARAR_CAKISMA_DOSYA_TAVAN:
            liste += ", … +%d" % (len(dosyalar) - _KARAR_CAKISMA_DOSYA_TAVAN)
        out.append("CAKISMA ADAYI: konu %s — %s %s GECERLI; yenisi eskisini yerine-gecti diye isaretlemedi "
                   "(motor hangisinin otorite oldugunu KARARLASTIRMAZ)" % (k, liste, "ikisi de" if len(dosyalar) == 2 else "hepsi de"))
    if konusuz:
        out.append("CAKISMA OLCULEMEDI: %d GECERLI kararda konu alani yok" % konusuz)
    return out


def _karar_sinif_yaz():
    """derle/devral cikti satiri (ASCII; son blok govdesi sayilarindan)."""
    if _KARAR_SINIF_SON[0]:
        print("KARAR SINIFI: " + " · ".join("%s %d" % (s, _KARAR_SINIF_SON[0][s]) for s, _ in _KARAR_GRUPLAR))


def _karar_satirlari(kok, rel, adlar):
    """[(`- ad — baslik — [durum: ...]`, sinif)] — dizindeki TUM adlar (tavan/kirpma `_karar_gruplari`nda)."""
    d = os.path.join(kok, *rel.split("/"))
    out = []
    for ad in adlar:
        dur = _karar_durum(os.path.join(d, ad))
        out.append(("- %s%s%s" % (ad, _karar_baslik(os.path.join(d, ad)), dur), _karar_sinif(dur)))
    return out


# KALEM P4-1 (besli-paket/IS_EMRI_P4_KARAR_ADRES_DEFTERI.md, 12 Eki 2026, Onur kilidi "karar adres defteri"). OLCULDU
# (Momentum d4b5417): kokte 24 `IS-EMRI-*` var, karar kaynagi gostermiyordu (kor okuma R1/R4'un kaynagi bunlar). Karar
# kaynagi = karar dizini (bugunku kural) + kok dizinde SABIT desenli `.md` (README'de ACIK) + `docs/decisions/*.md`.
# IKINCI blok YOK: ayni `karar-kaynagi` blogu genisler. Tavan 200 dosya (sirali ilk 200; kirpilan SAYILIR). Dosyalara DOKUNULMAZ.
_KARAR_KOK_DESEN = re.compile(r"^(?:IS-EMRI-.+|GOREV-.+|RFC-.+|DECISION.*|ADR-.+)\.md$", re.I)
_KARAR_KOK_TUR = (("IS-EMRI-", "IS-EMRI"), ("GOREV-", "GOREV"), ("RFC-", "RFC"), ("DECISION", "DECISION"), ("ADR-", "ADR"))
_KARAR_KAYNAK_TAVAN = 200
_KARAR_EK_DIZIN = "docs/decisions"


def _karar_kok_ekleri(kok):
    """[(rel, tur)] — kok dizindeki desenli `.md` duzenli dosyalar + `docs/decisions/` altindaki TUM `.md` (ust dizin duyarsiz
    aranir, proje DISINA bagli dizin OKUNMAZ). Sirasiz; tekilleme/siralama `_karar_kaynaklari`nda."""
    out = []
    try:
        adlar = os.listdir(kok)
    except OSError:
        adlar = []
    for ad in adlar:
        if _KARAR_KOK_DESEN.match(ad) and duzenli_dosya(os.path.join(kok, ad)):
            u = ad.translate(_SINIF_KATLA).upper()          # `İS-EMRİ-*` de eslesir (re.I): tur Turkce katlamayla bulunur
            out.append((ad, next((t for on, t in _KARAR_KOK_TUR if u.startswith(on)), "DECISION")))
    rel = _karar_dizin_coz(kok, _KARAR_EK_DIZIN)
    if rel and not kok_disina_mi(kok, os.path.join(kok, *rel.split("/"))):
        d = os.path.join(kok, *rel.split("/"))
        try:
            out += [(rel + "/" + x, "DECISION") for x in os.listdir(d)
                    if x.lower().endswith(".md") and duzenli_dosya(os.path.join(d, x))]
        except OSError:
            pass
    return out


def _karar_kaynaklari(kok, kd_adlar, kd):
    """-> ([(rel, tur)] SIRALI ilk TAVAN, toplam). Karar dizini dosyalari `ADR` (bugunku kural) + `_karar_kok_ekleri`;
    ayni yol tek kez (karar dizini kazanir); sira `rel` kucuk harf, sonra rel."""
    sozluk = {}
    kd = (_karar_dizin_coz(kok, kd) or kd) if kd else kd        # `.hafizarc`taki yazim diskteki gercek yazimla AYNI anahtar
    for rel, tur in _karar_kok_ekleri(kok):
        sozluk.setdefault(rel, tur)
    for ad in kd_adlar:
        sozluk[kd + "/" + ad] = "ADR"
    tum = sorted(sozluk.items(), key=lambda x: (x[0].lower(), x[0]))
    return tum[:_KARAR_KAYNAK_TAVAN], len(tum)


# KALEM P4-2 (ayni is emri): kaynak BASINA TEK kayit = ADRES (dosya:satir) + BIREBIR ALINTI. Motor YORUM YAPMAZ, OZETLEMEZ, CEVIRMEZ:
# `gerekce`/`bedel`/`alternatif` baslik satirlari (## / ###...; Turkce diyakritikten BAGIMSIZ esleme: ç/c ğ/g ı/i ö/o ş/s ü/u) ve satir ici
# `Gerekce:`/`Neden:`/`Rationale:` satirlari (satir basi ya da vurgu icinde) DISKTEKI metinle yazilir (<=160 kr; kirpilirsa `…` + beyan).
# Hic alan bulunmayan kayit `GEREKCESIZ` (sayilir, gizlenmez). Kod citlerinin (``` / ~~~) ICI taranmaz. Anlam OLCULMEZ: baslikta
# `Neden` geciyorsa "gerekce" der; gercekten gerekce olup olmadigi okuyucunun isidir. Blok tavani 8 KB: asilirsa kayit SIRASIYLA kirpilir,
# kirpilan sayi yazilir, HEPSI sayilir.
_KD_ALAN = (("gerekce", ("gerekce", "neden", "rationale", "why")),
            ("bedel", ("bedel", "odunlesim", "trade-off", "tradeoff", "sonuclar", "consequences", "kabul edilen")),
            ("alternatif", ("alternatif", "reddedilen", "alternatives", "rejected")))
_KD_ALAN_DESEN = tuple((a, re.compile(r"(?<![a-z0-9])(?:%s)" % "|".join(re.escape(k) for k in ks))) for a, ks in _KD_ALAN)
_KD_BASLIK = re.compile(r"^ {0,3}#{1,6}[ \t]+(\S.*?)[ \t#]*$")
_KD_CIT = re.compile(r"^ {0,3}(?:```|~~~)")
# Satir ici: anahtar satir basinda (liste/vurgu isaretlerinden sonra) ya da vurgu ACILISINDAN hemen sonra, en cok 40 kr sonra `:`
# (`*Gerekce: ...*`, `**Neden:** ...`, `*Kabul edilen odunlesim (adlandirildi):* ...`). `gerekce` icin `why` SATIR ICI sayilmaz.
_KD_ICI_ANAHTAR = {"gerekce": ("gerekce", "neden", "rationale"), "bedel": _KD_ALAN[1][1], "alternatif": _KD_ALAN[2][1]}
_KD_ICI_DESEN = tuple((a, re.compile(r"(?:^[\s>*+\-_0-9.)]*|[*_]{1,2}\s*)(?:%s)[^:\n]{0,40}:" % "|".join(
    re.escape(k) for k in _KD_ICI_ANAHTAR[a]))) for a, _k in _KD_ALAN)
# P4.1 KALEM 1 — satir ici `gerekce` alinti ONCELIGI (dosya basina <= _KD_ALINTI_ADET, sirayla doldurulur): (1) etiketli `Gerekce:`/`Neden:`/
# `Rationale:` · (2) satir BASINDA `Gerekcesi`/`Gerekce`/`Neden` sozcugu · (3) `🔴`/`**` vurgusu + ayni sozcuklerden biri (sozcuk siniri).
# Tablo (`|`) ve baslik satirlari bu siniflara GIRMEZ. Ayni satir en kucuk sinifta sayilir.
_KD_SINIF2 = re.compile(r"^[\s>*+\-_0-9.)]*[*_]*\s*(?:gerekcesi|gerekce|neden)(?![a-z0-9_])")
_KD_SINIF3 = re.compile(r"(?<![a-z0-9_])(?:gerekcesi|gerekce|neden)(?![a-z0-9_])")
_KD_YALNIZ_BASLIK = "(yalniz baslik: icerik icin dosyayi ac)"
_KD_OKU_TAVAN = 1 << 20           # dosya basina ilk 1 MiB taranir
_KD_ALINTI = 160
_KD_BASLIK_TAVAN = 80
_KD_BASLIK_ADET = 2               # alan basina baslik adresi: en cok 2 (fazlasi `+n baslik daha` ile SAYILIR)
_KD_ALINTI_ADET = {"gerekce": 3, "bedel": 1, "alternatif": 1}   # satir ici alinti: alan basina (gerekce: dosya basina <= 3)
_KD_BLOK_TAVAN = 8192             # TUM `karar-kaynagi` govdesi icin UTF-8 bayt tavani (kayit bolumu kalan butceyle kirpilir)
_KD_KAYIT_TAVAN = 280             # TEK kaydin UTF-8 bayt tavani (baslik + en az bir alan satiri HER ZAMAN; fazlasi `+ n satir daha` ile SAYILIR)
_KD_REZERV = 320                  # tavan satiri + bolum basligi + kirpma/durum dagilimi satiri + ozet (+ H7 maske satiri) icin ayrilan bayt
# P4.1 KALEM 2 — SIRA (deterministik): grup (alintili -> yalniz baslik -> GEREKCESIZ -> OLCULEMEDI), her grupta durum (GECERLI -> BEYANSIZ ->
# TASLAK -> GECERSIZ/SINIFLANAMADI), sonra dosya yolu. Butce dolunca cevap tasiyan GECERLI kayit TASLAK/bos kaydin onune gecer.
_KD_DURUM_SIRA = {"GECERLI": 0, "BEYANSIZ": 1, "TASLAK": 2}
_KD_DURUM_AD = ("GECERLI", "BEYANSIZ", "TASLAK", "GECERSIZ/SINIFLANAMADI", "OLCULEMEDI")


def _kd_katla(t):
    """Eslestirme icin Turkce diyakritikten bagimsiz kucuk harf (`_SINIF_KATLA` + NFKD, birlestirici isaretler atilir)."""
    t = unicodedata.normalize("NFKD", t.translate(_SINIF_KATLA))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def _kd_temizle(t, n):
    """-> (metin, kirpilan_orijinal_uzunluk ya da 0). NFC, backtick -> ', `](` -> `] (`, `kararlar/dddd-` kalibi kirilir (H4/H11
    motor blogunu aday/canli-link saymasin), ardisik bosluk tek; `n` krde kirpilir + `…`."""
    t = unicodedata.normalize("NFC", t).replace("`", "'").replace("](", "] (")
    t = re.sub(r"kararlar/(?=\d{4}-)", "kararlar /", t)
    t = re.sub(r"\s+", " ", t).strip()
    return (t[:n] + "…", len(t)) if len(t) > n else (t, 0)


def _kd_ici(n, ham, ici):
    """Baslik OLMAYAN bir satiri siniflar (`ici`ye ekler): etiketli (sinif 1: her alan) · satir basi sozcuk (2) · vurgulu sozcuk (3; yalniz
    `gerekce`). Baska alanin etiketini tasiyan satir `gerekce` sinif 2/3'e GIRMEZ. Tablo satiri hicbir sinifa girmez. Kayit: (satir_no,
    metin, sinif, `🔴`_yok): satir ici metin eslesme konumundan baslar (konum > 40 ise `…` onekiyle), `🔴` bayragi ORIJINAL satirdan."""
    t = ham.strip()
    if t.startswith("|"):
        return
    k = _kd_katla(t)
    yok = "🔴" not in t
    etiketli = False
    for alan, desen in _KD_ICI_DESEN:
        e = desen.search(k)
        if e:
            konum = e.start() if len(k) == len(t) else 0
            ici[alan].append((n, ("…" + t[konum:]) if konum > 40 else t, 1, yok))
            etiketli = True
    if etiketli:
        return
    if _KD_SINIF2.match(k):
        ici["gerekce"].append((n, t, 2, yok))
    elif ("🔴" in t or "**" in t) and _KD_SINIF3.search(k):
        ici["gerekce"].append((n, t, 3, yok))


def _kd_tara(p):
    """Dosya -> ({alan: [(satir_no, baslik_metni)]}, {alan: [(satir_no, satir, sinif, `🔴`_yok)]} satir ici) ya da (None, None) [OKUNAMADI].
    Kod citleri `kod_disi` ile (CommonMark; ikinci kopya YOK). `gerekce` satir ici alintilari ONCELIKLI siralanir (sinif, `🔴`, satir)."""
    try:
        with open(p, "rb") as f:
            satir = f.read(_KD_OKU_TAVAN).decode("utf-8", "replace").split("\n")
    except OSError:
        return None, None
    satir = [x.rstrip("\r") for x in satir]
    if satir:
        satir[0] = satir[0].lstrip("\ufeff")
    bas, ici = dict((a, []) for a, _k in _KD_ALAN), dict((a, []) for a, _k in _KD_ALAN)
    for n, (ham, s) in enumerate(zip(satir, kod_disi(satir)), 1):
        if not s.strip():
            continue
        m = _KD_BASLIK.match(s)
        if not m:
            _kd_ici(n, ham, ici)
            continue
        k = _kd_katla(m.group(1))
        for alan, desen in _KD_ALAN_DESEN:
            if desen.search(k):
                bas[alan].append((n, m.group(1)))
    ici["gerekce"].sort(key=lambda x: (x[2], x[3], x[0]))      # ONCELIK: sinif, `🔴` once, sonra satir sirasi
    return bas, ici


def _kd_durum(p):
    """`durum <P1 sinifi>` ya da `durum BEYANSIZ` (P1 sinifi AYNI sozlukten; ham beyan P1 gruplarinda/dosyada AYNEN durur)."""
    dur = _karar_durum(p)
    m = _SINIF_DEGER.search(dur)
    ham = m.group(1) if m else "BEYANSIZ"
    return "durum BEYANSIZ" if ham == "BEYANSIZ" else "durum %s" % _karar_sinif(dur)


def _kd_maske(t, isaret):
    """H7 maskesi (`_motor_blok_suz`) bu satiri DUSURURDU: True -> kayit ADRESI korur, metni yazmaz."""
    return bool(isaret) and kural_isareti_var(t, isaret)


def _kd_alan(rel, alan, bas, ici, isaret, verilen):
    """Tek alanin satirlari -> (alinti_satirlari, baslik_satirlari, fazla_sayi). Alintilar cevabin KENDISI (<= _KD_ALINTI_ADET[alan]);
    baslik adresleri <= _KD_BASLIK_ADET. `verilen`: AYNI satir ikinci alanda TEKRAR alintilanmaz. H7 isaretli satirin metni yazilmaz."""
    q, h = [], []
    adet = _KD_ALINTI_ADET[alan]
    yeni = [(n, t) for n, t, _sn, _e in ici.get(alan, []) if n not in verilen]
    for n, t in yeni[:adet]:
        verilen.add(n)
        if _kd_maske(t, isaret):
            q.append("  %s %s:%d (maskelendi: H7 isareti)" % (alan, rel, n))
            continue
        x, kes = _kd_temizle(t, _KD_ALINTI)
        q.append('  %s %s:%d "%s"%s' % (alan, rel, n, x, (" [kirpildi: %d kr]" % kes) if kes else ""))
    for n, t in bas.get(alan, [])[:_KD_BASLIK_ADET]:
        if _kd_maske(t, isaret):
            h.append("  %s %s:%d (maskelendi: H7 isareti)" % (alan, rel, n))
            continue
        y, kes = _kd_temizle(t, _KD_BASLIK_TAVAN)
        h.append("  %s %s:%d (%s)%s" % (alan, rel, n, y, (" [kirpildi: %d kr]" % kes) if kes else ""))
    if len(bas.get(alan, [])) > _KD_BASLIK_ADET:
        h.append("  %s +%d baslik daha (listelenmedi; sayildi)" % (alan, len(bas[alan]) - _KD_BASLIK_ADET))
    return q, h, max(0, len(yeni) - adet)


def _kd_say(x):
    """Bir kayit satirinin gizledigi satir sayisi (ozet satirlari icindeki sayilar dahil)."""
    m = re.match(r"  [a-z]+ \+(\d+) baslik daha", x)
    if m:
        return int(m.group(1))
    if x.startswith("  + satir daha (alintilanmadi"):
        return sum(int(v) for v in re.findall(r" (\d+)", x))
    return 1


def _kd_kes(g, zorunlu):
    """Kayit tavani (`_KD_KAYIT_TAVAN`): baslik + `zorunlu` indeksli satirlar HER ZAMAN kalir; digerleri tavana kadar; kesilen SAYILIR
    (ozet satirlarindaki sayilar dahil; H7 maskeli satir sayisi ayrica) ve BASLIK satirinin sonuna `(+n satir daha: kayit tavani; sayildi)`."""
    boy, kal, kes = 0, [], []
    for i, x in enumerate(g):
        boy += len(x.encode("utf-8")) + 1
        if i == 0 or i in zorunlu or boy <= _KD_KAYIT_TAVAN:
            kal.append(x)
        else:
            boy -= len(x.encode("utf-8")) + 1
            kes.append(x)
    if not kes:
        return g
    mk = sum(1 for x in kes if "(maskelendi: H7 isareti)" in x)
    kal[0] += " (+%d satir daha: kayit tavani; sayildi%s)" % (sum(_kd_say(x) for x in kes), ("; H7 maskeli %d" % mk) if mk else "")
    return kal


def _kd_alintili(g):
    """Kayit satirlari arasinda ALINTI METNI (`<alan> <yol>:<n> "..."`) var mi."""
    return any(re.match(r'  (?:gerekce|bedel|alternatif) \S+:\d+ "', x) for x in g[1:])


def _kd_kayit(kok, rel, tur, isaret=None):
    """-> ([satirlar], 'bos' | 'olculemedi' | '', alintili_mi, durum_adi). Baslik satiri + (yalniz BULUNAN) alan satirlari: once ALINTILAR
    (alan sirasiyla), sonra baslik adresleri; hic alan yoksa `GEREKCESIZ <yol>`; okunamayan dosya `OLCULEMEDI <yol>`. Kayit tavani: baslik
    + her alanin ILK alintisi (yalniz GECERLI kayitta; digerlerinde yalniz ilk satir) HER ZAMAN. Yalniz BASLIK adresi kalmissa beyan
    (`_KD_YALNIZ_BASLIK`)."""
    p = os.path.join(kok, *rel.split("/"))
    bas, ici = _kd_tara(p)
    b = _karar_baslik(p)[3:] or "-"
    stem = os.path.splitext(os.path.basename(rel))[0].replace("`", "'")
    if _kd_maske(b, isaret):
        b = "(baslik maskelendi: H7 isareti)"
    if _kd_maske(stem, isaret):
        stem = "(ad maskelendi)"
    drm = _kd_durum(p)
    ad = drm.split(" ")[1] if " " in drm else "BEYANSIZ"
    g = ["- K-%s · %s · %s · %s" % (stem, b, tur, drm)]
    if bas is None:
        return g + ["  OLCULEMEDI %s (okunamadi)" % rel], "olculemedi", False, ad
    verilen, fazla, q, h, zor = set(), [], [], [], set()
    for alan, _k in _KD_ALAN:
        qa, ha, f = _kd_alan(rel, alan, bas, ici, isaret, verilen)
        if qa and ad == "GECERLI":
            zor.add(len(q) + 1)                 # her alanin ILK alintisi (baslik satirindan sonraki indeks)
        q += qa
        h += ha
        if f:
            fazla.append("%s %d" % (alan, f))
    g += q + h
    if fazla:
        g.append("  + satir daha (alintilanmadi; sayildi): %s" % " · ".join(fazla))
    if len(g) == 1:
        return g + ["  GEREKCESIZ %s" % rel], "bos", False, ad
    g = _kd_kes(g, zor | {1})
    alintili = _kd_alintili(g)
    if not alintili and not any("(maskelendi: H7 isareti)" in x for x in g):
        g[0] += " " + _KD_YALNIZ_BASLIK         # yalniz BASLIK adresi: bos tahminle doldurulmaz, okuyucu dosyaya gonderilir
    return g, "", alintili, ad


def _karar_ek_satirlari(kok, kd, kd_adlar, butce=_KD_BLOK_TAVAN, isaret=None):
    """Blok govdesine eklenen KAYIT bolumu: [tavan satiri] + baslik + kaynak basina kayit (`butce` bayta kadar, SIRALI) + kirpma satiri +
    kesilenlerin durum dagilimi + `KARAR DEFTERI: ...` ozeti (HEPSI sayilir). Kaynak yoksa [] (karar dizini de ek kaynak da yok: blok
    bugunku gibi). SIRA (deterministik): grup (alintili -> yalniz baslik -> GEREKCESIZ -> OLCULEMEDI), her grupta durum (GECERLI ->
    BEYANSIZ -> TASLAK -> digerleri), sonra dosya yolu."""
    liste, toplam = _karar_kaynaklari(kok, kd_adlar, kd)
    if not liste:
        return []
    out = ["KARAR KAYNAGI: %d dosya, %d tarandi" % (toplam, _KARAR_KAYNAK_TAVAN)] if toplam > _KARAR_KAYNAK_TAVAN else []
    adr = gerekcesiz = olculemedi = bayt = kirpilan = 0
    kesilen = [0, 0, 0, 0, 0]
    kayitlar = []
    for rel, tur in liste:
        satir, bos, alintili, ad = _kd_kayit(kok, rel, tur, isaret)
        grup = 3 if bos == "olculemedi" else 2 if bos else 0 if alintili else 1
        kayitlar.append((grup, 4 if grup == 3 else _KD_DURUM_SIRA.get(ad, 3), rel.lower(), rel, satir, bos, tur))
        adr += tur == "ADR"
        gerekcesiz += bos == "bos"
        olculemedi += bos == "olculemedi"
    ozet = ("KARAR DEFTERI: %d ADR + %d IS-EMRI/diger tarandi · %d karar · %d GEREKCESIZ%s"
            % (adr, len(liste) - adr, len(liste), gerekcesiz, (" · %d OLCULEMEDI" % olculemedi) if olculemedi else ""))
    if butce < _KD_REZERV:                  # P1 gövdesi butceyi doldurdu: kayit bolumu LISTELENMEZ, yalniz ozet (tavan asilmaz)
        return out + [ozet + " · kayitlar listelenmedi (butce)"]
    out.append("KARAR DEFTERI (adres + birebir alinti; motor yorum yapmaz, dosyalara dokunulmaz):")
    doldu = False
    for grup, drm, _rl, _r, satir, bos, tur in sorted(kayitlar, key=lambda x: x[:4]):
        boy = sum(len(x.encode("utf-8")) + 1 for x in satir)
        doldu = doldu or bayt + boy > butce - _KD_REZERV
        if doldu:
            kirpilan += 1
            kesilen[drm] += 1
        else:
            out += satir
            bayt += boy
    if kirpilan:
        out.append("… +%d kayit (listelenmedi; hepsi sayildi)" % kirpilan)
        out.append("listelenmedi: " + " · ".join("%s %d" % (a, n) for a, n in zip(_KD_DURUM_AD, kesilen) if n))
    out.append(ozet)
    return out


def _karar_blok_govdesi(y, kd, isaret=None):
    """Blok govdesi (liste) ya da None (kayitli yol proje DISINA bagli: bloga DOKUNMA). Dizin YOKSA blok
    'YOK (kayitli: ...)' der — sessizce DUSMEZ. Motorun kendi karar dizini (ADR'li ise) AYNI gruplara girer
    (ayni sozluk). ADR satirlari dort SINIF grubunda (P1)."""
    _KARAR_SINIF_SON[0] = None
    yol = os.path.join(y.kok, *kd.split("/")) if kd else ""
    if yol and kok_disina_mi(y.kok, yol):
        return None
    adlar = _karar_adlari(y.kok, kd) if kd and os.path.isdir(yol) else []
    motor = adr_listesi(y)                # TERSINE DONUS K1: `kur` projesinin kendi `kararlar/`i (kayitli `karar_dizini` "" olsa da) KARAR KAYNAGIDIR
    if not kd and not motor and not _karar_kaynaklari(y.kok, adlar, kd)[0]:
        return None                       # karar dizini YOK, kararlar/ bos ve ek kaynak YOK: blok yok (bugunku davranis)
    g = ["> Motor (devral/derle) uretti: projenin KENDI karar kayitlari asagidaki dizindedir; dosyalara "
         "dokunulmaz, tasinmaz, kopyalanmaz. Hangisinin otorite oldugunu motor KARARLASTIRMAZ."]
    girdi = []
    if kd and not os.path.isdir(yol):
        g.append("- karar dizini: YOK (kayitli: %s)" % kd)
    elif kd:
        g.append("- karar dizini: %s (%d dosya%s)"
                 % (kd, len(adlar), "" if adlar else " — NNNN-*.md / ADR-*.md desenli dosya yok"))
        girdi = _karar_satirlari(y.kok, kd, adlar)
    if motor:
        g.append("- motorun kendi karar dizini (otorite sorusu motora bagli DEGIL): %d dosya" % len(motor))
        for k in motor:
            dur = _karar_durum(os.path.join(y.kararlar, k["dosya"]))
            girdi.append(("- %s%s%s" % (k["dosya"], (" — " + k["meta"]["baslik"]) if k["meta"].get("baslik") else "",
                                        dur), _karar_sinif(dur)))
    if girdi:
        satirlar_, _KARAR_SINIF_SON[0] = _karar_gruplari(girdi, _karar_cakisma_satirlari(*_karar_cakismalari(y, kd)))
        g += satirlar_
    kullanilan = sum(len(x.encode("utf-8")) + 1 for x in g)       # P1 govdesi AYNEN kalir; kayit bolumu KALAN butceyle
    return g + _karar_ek_satirlari(y.kok, kd, adlar, _KD_BLOK_TAVAN - kullanilan, isaret)


def _devral_karar_blogu(y, rc, canli_p):
    """`cmd_devral`in TEK cagri noktasi (dal eklemez). Cipa'dan ONCE: blok devir tabanina girer (beyan
    gerekmez); sonraki degisimler `derle` log-compaction yoluyla muhasebelenir."""
    govde = _karar_blok_govdesi(y, _karar_dizini_rc(rc), rc["kural_isaretleri"])
    if govde is None:
        return
    _karar_sinif_yaz()
    L = satirlar(canli_p)
    yeni = _motor_blogu_esitle(y, rc, L, None, None, _KARAR_KONU, _KARAR_KONU_ACIKLAMA, govde, True)
    if yeni != L:
        yaz(canli_p, "\n".join(yeni))


def _devral_karar_konusu(y, rc):
    """`karar-kaynagi` konusunu KONULAR.md'ye ekler (H10 sozluk kapisi motorun kendi blogunu reddetmesin).
    DEVIR halkasindan ONCE cagrilir: politika dosyasi o halkanin yukune girer (ayri halka gerekmez)."""
    if ((_karar_dizini_rc(rc) or _karar_kok_ekleri(y.kok)) and os.path.isfile(y.konular)
            and not re.search(r"^\|\s*%s\s*\|" % _KARAR_KONU, oku(y.konular), re.M)):
        yaz(y.konular, oku(y.konular).rstrip("\n") + "\n| %s | %s |\n" % (_KARAR_KONU, _KARAR_KONU_ACIKLAMA))


# ---------------------------------------------------------------- ISIRMA KANITI

def _kapi_metni(kok, siki=False):
    # -X utf8 ZORUNLU: Windows'ta cocuk surecin stdout kodlamasi varsayilan olarak cp1254'tur;
    # biz utf-8 okudugumuz icin '·' ve '—' bozuk cikardi (Windows sinamasinda olculdu).
    # KALEM 3 (besli-paket/IS_EMRI_H1_ISIR_SIKB.md, 28 Eyl 2026, Onur kilidi): `siki`
    # YALNIZ acikca True verilince arguman listesinin SONUNA `--siki` eklenir.
    # Varsayilan cagri BIREBIR eskisidir (ayni arguman listesi, ayni ortam). Gerekce:
    # H1'in eksen-6 dali yalniz `kapi --siki` altinda kosar; bayraksiz `isir` ona
    # HIC erisemiyordu (olculdu 28 Eyl, Cowork).
    ortam = dict(os.environ, PYTHONIOENCODING="utf-8")
    argv = [sys.executable, "-X", "utf8", os.path.abspath(__file__), "kapi", "--kok=" + kok]
    if siki:
        argv.append("--siki")
    r = subprocess.run(argv,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=ortam)
    return r.returncode, (r.stdout or "") + (r.stderr or "")

def _gecici_sil(yol):
    """W1 (Onur kilidi 4 Eki 2026): gecici dizini SIL. `rmtree(..., ignore_errors=True)` Windows'ta salt-okunur
    dosyayi (git objeleri 0444) ve POSIX'te yazilamaz alt dizini SESSIZCE birakiyordu (olculdu: tek
    `hook_mutanti` kosumu Windows'ta 9 artik, %TEMP%'te 9.179 birikmis). Hata gelince girdiyi (ve KOKUN
    ICINDEYSE ustunu) yazilabilir yapip bir kez yeniden dener; yine silinemezse stderr'e TEK satir.
    stdout'a YAZMAZ, cikis kodu sozlesmesi DEGISMEZ. Kokun USTUNE ve sembolik baglantiya chmod YOK."""
    yol = os.path.normpath(os.fspath(yol))

    def onar(fonk, p, *_):
        hedef = [p] if not os.path.islink(p) else []
        if os.path.dirname(p).startswith(yol):
            hedef.append(os.path.dirname(p))
        for h in hedef:
            try:
                os.chmod(h, stat.S_IRWXU)
            except OSError:
                pass
        try:
            fonk(p)
        except OSError:
            pass
    shutil.rmtree(yol, **({"onexc": onar} if sys.version_info >= (3, 12) else {"onerror": onar}))
    if os.path.lexists(yol):
        print("GECICI DIZIN SILINEMEDI: %s" % yol, file=sys.stderr)


class MutantKurulamadi(Exception):
    """Mutantin KENDISI kurulamadi (ör. beklenen bölüm yok). Bu, kapinin kör oldugu
    anlamina GELMEZ — testin kendi hatasidir ve AYRI raporlanir.
    (Fable Bulgu 3: eskiden StopIteration yutulup 'KACTI' -> sahte 'KAPI KOR' oluyordu.)"""


class MutantUygulanmaz(Exception):
    """KALEM 1 (IS_EMRI_UYGULANMAZ.md, 7 Eyl 2026): mutant projede OLMAYAN bir
    ONKOSULA (burada: git) bagli oldugu icin HIC KURULAMAZ — bu `MutantKurulamadi`
    (SINANMADI, exit 2 uretir) ile AYNI SEY DEGILDIR. UYGULANMAZ ne kapi korlugudur
    ne de test kurulum hatasi; olcum EKSENI bu projede yok. Cikis kodunu ETKILEMEZ
    ve 'kosulan mutant' sayisina GIRMEZ — SINANMADI'nin exit 2 uretme davranisi
    (git VAR ama kurulum yine de bozuksa) BIREBIR korunur, iki hal KARISTIRILMAZ."""


def _isir_devral_argv(r):
    """B1 KATMAN 1: `isir`in M-DEVIR / M-KILITK sinamalari `devral`i bu argumanlarla cagirir — kopyadaki
    `.hafizarc`in KAYITLI rol eslemesi (`canli` + `kural_evi_dosya`, `rc_oku` ciktisi) `--esle` olur.
    SAF fonksiyon (dosya/surec yok). Kenar: `--esle` degerini VIRGULLE boler, oysa virgullu bir ad
    TABLO TARAFINDAN mesru taninabilir (OLCULDU: `A,B_HAFIZA.md` duz devralda exit 0) — saf turetme
    calisan bir projeyi BOZARDI. Virgullu `canli`da `--esle` HIC verilmez (duz devral; durursa katman 2
    KURULAMADI der); virgullu `kural` atlanir (rol olculen kola etki etmez); bos `kural` verilmez.
    Dosya VARLIGI sorulmaz (`cli_yol_coz` yalniz kok icinde kalmayi ister)."""
    canli, kural = r.get("canli") or "", r.get("kural_evi_dosya") or ""
    if "," in canli:
        return ["devral"]
    esle = "canli=" + canli
    if kural and "," not in kural:
        esle += ",kural=" + kural
    return ["devral", "--esle=" + esle]


def cmd_isir(a):
    """KOR KAPI PROTOKOLU: her kapi icin bilerek bir mutant kur, kapinin ISIRDIGINI kanitla.
    Kirli kopyada YAKALAMALI, temiz surumde YAKALAMAMALI. Isirmayan kapi = OLCUM YOK."""
    import tempfile
    kok = kok_bul(a.kok); rc = rc_oku(kok); Y(kok, rc)

    kod, cikti = _kapi_metni(kok)
    if kod != 0:
        # O-4: bu, "KAPI KOR" ile ayni cikis koduna (1) katlaniyordu; oysa burada
        # ISIRMA HIC OLCULMEDI. Ayri kod: 4.
        print("UYARI: TEMIZ surum zaten FAIL veriyor — once onu duzelt, sonra isirma sina.")
        print("       (cikis kodu 4 = 'isirma OLCULMEDI'; kor kapi 1'dir.)")
        print(cikti)
        return 4

    kurulamayan = []
    uygulanmaz = []   # KALEM 1 (IS_EMRI_UYGULANMAZ.md): projede git yok -> AYRI eksen,
                      # SINANMADI DEGIL; cikis kodunu etkilemez, "kosulan" sayisina girmez.

    def mutant(ad, kapi, degistir, icerik_parcasi=None, siki=False):
        """KALEM 1+2+3 (besli-paket/IS_EMRI_H1_ISIR_SIKB.md, 28 Eyl 2026, Onur kilidi
        A+B): eslesme TAM etikettir; eski onek dali (etiket + tire) `[H1-KOVA]`
        satirini `[H1]` sayiyordu -> "satir KAYIP" fail()'i sokulunce ayni kaybi
        H1-KOVA da gordugu icin M-H1 yine ISIRDI diyordu (ORTUSEN TESPIT MASKELER,
        olculdu 28 Eyl, Cowork). `icerik_parcasi` verilirse `mutant_git`teki kalibin
        AYNISI: etiket VE o metin ciktida BIRLIKTE gecmeli. `siki` yalniz eksen-6
        mutantina verilir (`_kapi_metni` varsayilani degismedi). Uc parametrenin
        varsayilani eski davranisin BIREBIR kendisidir (onek dali haric)."""
        tmp = tempfile.mkdtemp(prefix="hafiza_isir_")
        hedef = os.path.join(tmp, "p")
        shutil.copytree(kok, hedef, ignore=shutil.ignore_patterns(".git", "node_modules"))
        try:
            try:
                degistir(hedef)
            except (MutantKurulamadi, StopIteration, KeyError, FileNotFoundError,
                    ValueError, IndexError) as e:
                # Y-3: ValueError/IndexError de bir TEST KURULUM hatasidir (bozuk defter,
                # bos dizin vb.), KAPI HUKMU degildir. Ayri raporlanir.
                # NOT: oldur()'un SystemExit'i Exception DEGILDIR; bilerek buradan kacar —
                # gercek projenin defteri bozuksa `isir` "20/20 ISIRDI" dememeli, DURMALI.
                raise MutantKurulamadi("%s: %s" % (type(e).__name__, e))
            k, c = _kapi_metni(hedef, siki)
            yakalandi = (k != 0) and (("[%s]" % kapi) in c)
            parca_ok = (icerik_parcasi is None) or (icerik_parcasi in c)
            return (yakalandi and parca_ok), k, c
        finally:
            _gecici_sil(tmp)

    def mutant_git(ad, kapi, degistir, icerik_parcasi=None):
        """KALEM 1 (IS_EMRI_ISIR_GIT_VE_ORTAM_KAPISI.md, 7 Eyl 2026): `mutant()`e
        DOKUNULMADI — o hala `.git`i atar. Bu, YALNIZ git'e bagli hukumleri sinamak
        icin AYRI bir cerceve: kopya `.git` DAHIL alinir, boylece kopyanin icinde
        git kok kontrolu True doner ve H12/H14'un git kolu ERISILEBILIR olur.

        UYGULANMAZ vs SINANMADI (IS_EMRI_UYGULANMAZ.md, 7 Eyl 2026 — OLCULEN
        REGRESYON): git BINARY yoksa (arac/makine eksigi) BU HALA SINANMADI'dir
        — degismedi. Ama PROJENIN KENDISINDE (`kok`) git yoksa bu KAPI KORLUGU
        DEGIL, olcum ekseni bu projede yoktur -> MutantUygulanmaz firlatilir;
        cagiran yer bunu AYRI bir 'UYGULANMAZ' listesine yazar, cikis kodunu
        ETKILEMEZ ve 'kosulan mutant' sayisina GIRMEZ. `_git_kokte_mi` KULLANILIR
        (worktree/gitfile/submodule saglikli 'git VAR' der; ciplak `os.path.exists`
        bunlari kaçırırdı — gitfile_korlugu_mutanti'nin sinadigi AYNI sinif).

        POZITIF KONTROL (Olcut b/(3), ISTENEN): git VAR ama kopya yine de `.git`
        tasimiyorsa (kurulum/kopya hatasi) bu SESSIZCE YESIL KALMAZ —
        MutantKurulamadi firlatilir, cagiran yer bunu SINANMADI listesine yazar
        (asagidaki dongu, mevcut `kurulamayan` mekanizmasiyla; M-H9 icin de
        kullanilan AYNI yol). UYGULANMAZ bir KACIS KAPISI DEGILDIR: git VARKEN
        kurulum bozulursa SINANMADI + exit 2 BIREBIR korunur.

        `icerik_parcasi` verilirse (ör. H12'nin/H14'un YENI cumlesinden bir parca),
        yalniz `[kapi]` etiketi degil o METIN de cikista GECMELI — yoksa kapi eski
        (genel) cumleye duserek 'ISIRDI' gorunup asil YENI dali SINAMAMIS olurdu."""
        if not shutil.which("git"):
            raise MutantKurulamadi("git yok — mutant_git git'e bagli, SINANMADI")
        if not _git_kokte_mi(kok):
            raise MutantUygulanmaz("projede git yok")
        tmp = tempfile.mkdtemp(prefix="hafiza_isir_g_")
        hedef = os.path.join(tmp, "p")
        shutil.copytree(kok, hedef, ignore=shutil.ignore_patterns("node_modules"))
        try:
            if not os.path.exists(os.path.join(hedef, ".git")):
                raise MutantKurulamadi(".git kopyalanmadi (mutant_git pozitif kontrolu basarisiz)")
            try:
                degistir(hedef)
            except (MutantKurulamadi, StopIteration, KeyError, FileNotFoundError,
                    ValueError, IndexError) as e:
                raise MutantKurulamadi("%s: %s" % (type(e).__name__, e))
            k, c = _kapi_metni(hedef)
            # KALEM 1 (IS_EMRI_H1_ISIR_SIKB.md, 28 Eyl 2026): `mutant()` ile AYNI kural,
            # eslesme TAM etiket (onek dali kalkti).
            etiketli = (k != 0) and (("[%s]" % kapi) in c)
            parca_ok = (icerik_parcasi is None) or (icerik_parcasi in c)
            return (etiketli and parca_ok), k, c
        finally:
            _gecici_sil(tmp)

    def _git_hooksuz(h):
        """Y3 (Onur kilidi 4 Eki 2026): mutant kopyasindaki HER git cagrisinin ON EKI.
        Kopya `.git`i KULLANICININ hook'larini da tasir (`hook --kur`un pre-commit'i
        dahil); `git commit` onlari kosturur, hook kopyada KIRMIZI kapiyi gorup commit'i
        durdurur ve kurulum KURULAMADI olur — mutantlar kapiyi sinamadan once hook'a
        takilir (olculdu: hook'lu projede isir 81/81 degil, KURULAMADI'li). `--no-verify`
        yetmez (post-commit gibi hook'lari atlamaz); kum havuzundaki BOS dizin
        `core.hooksPath` ile gosterilir (komut satiri `-c` repo ayarini ezer).
        Kullanicinin asil deposuna dokunulmaz: ayar yalniz bu komutun ortaminda."""
        bos = os.path.join(os.path.dirname(h), "bos_hooks")
        os.makedirs(bos, exist_ok=True)
        return ["git", "-c", "core.hooksPath=" + bos, "-C", h]

    def _git_kimlik_kur(h):
        """mutant_git kopyalarinda commit atabilmek icin YEREL git kimligi — KURULU
        makine ayarina DOKUNMADAN, yalniz bu tek kullanimlik tmp kopyada."""
        subprocess.run(_git_hooksuz(h) + ["config", "user.email", "t@t"], capture_output=True)
        subprocess.run(_git_hooksuz(h) + ["config", "user.name", "t"], capture_output=True)
        return dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def _h12g_damgayi_eskit_ve_commitle(h, gun_once):
        """M-H12g/M-H14g ORTAK KURULUM: canli hafizanin '> Son guncelleme:' damgasini
        GUN_ONCE gun geriye ceker, SONRA bu degisikligi COMMIT'LER. Sonuc: git'e gore
        defter TAM SIMDI degisti (t_git = simdi), ama damganin KENDI METNI eski
        (t_son = gun_once gun once) -> t_git > t_son. Bu, H12 satir 4638 / H14 satir
        4909'un sinadigi TAM senaryodur: 'kayit birakildi, damga donmus'."""
        ort = _git_kimlik_kur(h)
        cp = _canli(h)
        eski = (_dt.date.today() - _dt.timedelta(days=gun_once)).isoformat()
        L = satirlar(cp)
        degisti = False
        for k, s in enumerate(L):
            if "Son g" in s and "ncelleme" in s:
                L[k] = tarih_damgasini_guncelle(s, eski); degisti = True; break
        if not degisti:
            raise MutantKurulamadi("'Son guncelleme' satiri yok")
        yaz(cp, "\n".join(L))
        subprocess.run(_git_hooksuz(h) + ["add", "-A"], capture_output=True)
        rc_commit = subprocess.run(
            _git_hooksuz(h) + ["commit", "-q", "-m", "damga eskitildi, defter commit'lendi (mutant_git)"],
            capture_output=True, env=ort)
        if rc_commit.returncode != 0:
            raise MutantKurulamadi("git commit basarisiz: %s"
                                    % rc_commit.stderr.decode("utf-8", "replace")[:150])

    def m_h12g(h):
        """M-H12g (mutant_git, .git DAHIL): hafiza defteri COMMIT'LENDI ama icindeki
        damga eski birakildi -> t_git > t_son. Kapi YENI H12 cumlesini basmali
        ('... defterler git'te ... commit'lenmis ...'); satir 4638 sabote edilirse
        (git kolu silinirse/atlanirsa) bu mutant eski cumleye duser ve KACAR."""
        _h12g_damgayi_eskit_ve_commitle(h, rc["bayatlik_gun"] + rc["hafiza_gecikme_gun"] + 10)

    def m_h14g(h):
        """M-H14g (mutant_git, .git DAHIL, AYNI agac): M-H12g ile AYNI kurulumun
        USTUNE proje tarafinda (hafiza DISI) kayitsiz bir dosyaya dokunulur ki
        H14'un 'proje ilerledi' farki da esigi assin. Kapi YENI H14 cumlesini
        basmali ('HAFIZA YAZILDI, TARIH DAMGASI DONMUS'); satir 4909 sabote
        edilirse bu mutant eski 'PROJE ILERLEDI' cumlesine duser ve KACAR."""
        _h12g_damgayi_eskit_ve_commitle(h, rc["bayatlik_gun"] + rc["hafiza_gecikme_gun"] + 10)
        yaz(os.path.join(h, "_h14g_calisma_izi.md"), "bugun calisildi, commitlenmedi\n")

    def m_h9(h):
        """M-H9 (mutant_git, .git DAHIL) — eksen 'git'te IZLENMIYOR' (H9 izlenirlik):
        kimlik kurulur, HER SEY `add -A` ile izlenir, `_ZINCIR.jsonl` index'ten
        CIKARILIR ve COMMIT'lenir. Commit'i mutantin KENDISI atar: sablon/README
        akisinda git VAR ama commit YOK -> H9 'HENUZ COMMIT YOK' dalina duser ve bu
        satira HIC ulasilmaz (olculdu). Git bozuksa `add`/`commit` basarisiz olur ->
        MutantKurulamadi (SINANMADI, sahte KOR degil)."""
        ort = _git_kimlik_kur(h)
        zincir = os.path.join(_hdir(h), "_ZINCIR.jsonl")
        if not os.path.isfile(zincir):
            raise MutantKurulamadi("_ZINCIR.jsonl yok")
        rel = _rel(zincir, h)
        r = subprocess.run(_git_hooksuz(h) + ["add", "-A"], capture_output=True)
        if r.returncode != 0:
            raise MutantKurulamadi("git add basarisiz: %s"
                                    % r.stderr.decode("utf-8", "replace")[:120])
        if subprocess.run(_git_hooksuz(h) + ["ls-files", "--error-unmatch", rel],
                          capture_output=True).returncode == 0:
            r = subprocess.run(_git_hooksuz(h) + ["rm", "--cached", "-q", "--", rel],
                               capture_output=True)
            if r.returncode != 0:
                raise MutantKurulamadi("zincir index'ten cikarilamadi: %s"
                                        % r.stderr.decode("utf-8", "replace")[:120])
        r = subprocess.run(_git_hooksuz(h) + ["commit", "-q", "--allow-empty", "-m",
                                              "isir M-H9: zincir index'ten cikarildi (mutant_git)"],
                           capture_output=True, env=ort)
        if r.returncode != 0:
            raise MutantKurulamadi("git commit basarisiz: %s"
                                    % r.stderr.decode("utf-8", "replace")[:150])
        if subprocess.run(_git_hooksuz(h) + ["ls-files", "--error-unmatch", rel],
                          capture_output=True).returncode == 0:
            raise MutantKurulamadi("zincir HALA izleniyor (kurulum etkisiz)")

    def _komut(hedef, *argv):
        """Mutant kopyasinda gercek bir komut kosar; (cikis_kodu, cikti) doner."""
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__)]
                           + list(argv) + ["--kok=" + hedef],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def _devral_kos(alt, r2, kanit=None):
        """M-DEVIR / M-KILITK ORTAK `devral` cagrisi (B1, Onur kilidi 4 Eki 2026).

        OLCULDU (Momentum kopyasi, OLCUM_RAPORU_04EKIM_DENEME_V7.md): `canli` rolu
        otomatik taninmayan bir projede (CLAUDE.md + DURUM.md; DURUM.md `gunluk`
        sayilir) `--esle`siz devral rol kontrolunde `DEVIR DURDU` ile DURUYOR, iki
        mutantin olctugu kola hic varilmiyor ve `isir` sahte "KAPI KOR" (exit 1)
        veriyordu; ayni adimlar `--esle`li 3/3 kayda gecti. Iki katman:
        KATMAN 1 (OLC): roller kopyadaki `.hafizarc`in KAYITLI eslemesinden turetilen
        `--esle` ile verilir (`_isir_devral_argv`) — kapi bu proje seklinde de
        GERCEKTEN sinanir.
        KATMAN 2 (KORU): devral yine de durursa (exit != 0) ve sinamanin KENDI olctugu
        durma imzasi (`kanit`; M-KILITK icin kilit mesaji, M-DEVIR icin YOK) ciktida
        YOKSA, olculen kola VARILAMAMISTIR: bu KOR degil KURULAMADI'dir (cikis kodu 2;
        doktrin 2 — olculemeyen KOR ilan edilmez). Yuklem BILINCLI `DEVIR DURDU` alt
        dizesinden GENISTIR: OLCULDU (15 vaka), o alt dize 10 on-kosul durmasinin
        yalniz 5'ini yakaliyordu (--esle ayristirma, agactaki baska `.kilit`, salt-okunur
        canli, yapi durmasi kaciyordu); `exit != 0` 10/10, olculen vakalarin HICBIRINI
        (temiz, sabotajli, beklenen kilit durmasi) maskelemiyordu. Bedeli (gizlenmez):
        yazim basladiktan SONRA gercek bir devral coksmesi KACTI yerine KURULAMADI olur
        — komut yuksek sesle dustu, ilk `HATA:` satiri asagida AYNEN basilir."""
        k, c = _komut(alt, *_isir_devral_argv(r2))
        if k != 0 and (kanit is None or kanit not in c):
            raise MutantKurulamadi("devral olculen basamaga varmadan durdu (exit %d): %s"
                                   % (k, next((s for s in c.splitlines()
                                               if s.startswith("HATA:")), "")[:140]))
        return k, c

    def komut_sinamasi(ad, dene):
        """FABLE 3. TUR: B-2/B-3 ve B-5 birer KAPI olcumu degil, KOMUT DAVRANISIDIR
        (kok disina yazma reddediliyor mu; kilit sahipligi doguru mu). Kapi mutanti
        cercevesine zorla sokmak 'kapi isirdi' yanilsamasi uretirdi. Bu yuzden ayri
        bir cerceve — ama AYNI sozlukle raporlanir: ISIRDI / KACTI / KURULAMADI."""
        tmp = tempfile.mkdtemp(prefix="hafiza_isir_k_")
        hedef = os.path.join(tmp, "p")
        shutil.copytree(kok, hedef, ignore=shutil.ignore_patterns(".git", "node_modules"))
        try:
            try:
                return dene(hedef, tmp)
            except (MutantKurulamadi, StopIteration, KeyError, FileNotFoundError,
                    ValueError, IndexError) as e:
                raise MutantKurulamadi("%s: %s" % (type(e).__name__, e))
        finally:
            _gecici_sil(tmp)

    def k_kacis(hedef, tmp):
        """M-KACIS — B-2/B-3: CLI yol argumani proje agacinin DISINA cikabiliyor mu?"""
        disarida = os.path.join(tmp, "KURBAN.md")
        yaz(disarida, "KURBAN-ORIJINAL\n")
        once = oku(disarida)
        cp = _canli(hedef)
        satir = "- kacis-mutanti-tasinabilir-satir"
        with open(cp, "a", encoding="utf-8", newline="\n") as f:
            f.write(satir + "\n")
        hd = _hdir(hedef)
        ars = [f for f in sorted(os.listdir(hd)) if re.match(r"^HAFIZA_.*\.md$", f)]
        if not ars:
            raise MutantKurulamadi("arsiv dosyasi yok")
        with open(os.path.join(hd, ars[0]), "a", encoding="utf-8", newline="\n") as f:
            f.write(satir + "\n")
        n = len(satirlar(cp)) - 1
        k1, c1 = _komut(hedef, "emekli", "--hedef=../../../KURBAN.md",
                        "--not=kacis mutanti kok disina yazma denemesi", "%d-%d" % (n, n))
        dis_sir = os.path.join(tmp, "DIS_SIR.md")
        yaz(dis_sir, "a BASLA gizli BITIS b\n")
        k2, c2 = _komut(hedef, "korunan", "--dosya=../DIS_SIR.md", "--bas=BASLA",
                        "--son=BITIS", "--gerekce=kacis mutanti kok disi okuma denemesi")
        yazma_engellendi = (k1 != 0) and (oku(disarida) == once)
        okuma_engellendi = (k2 != 0) and ("../DIS_SIR.md" not in
                                          (oku(os.path.join(hd, "_KORUNAN.json"))
                                           if os.path.isfile(os.path.join(hd, "_KORUNAN.json"))
                                           else ""))
        ok = yazma_engellendi and okuma_engellendi
        return ok, 0 if ok else 1, ("emekli --hedef: %s (exit %d)\nkorunan --dosya: %s (exit %d)\n%s%s"
                                    % ("REDDEDILDI" if yazma_engellendi else "KOK DISINA YAZDI", k1,
                                       "REDDEDILDI" if okuma_engellendi else "KOK DISINDAN OKUDU", k2,
                                       c1[:200], c2[:200]))

    def k_aklama(hedef, tmp):
        """M-AKLAMA — KENDI BULDUGUMUZ, B-1'IN KARDESI.

        Denetci yalniz zinciri 0 BAYTA indirmeyi olctu. Ama SILMEK de ayni aklamayi
        yapiyordu: kapi "zincir YOK" diye FAIL veriyor, kullanici `muhur` (ya da
        idempotent `kur`) kosunca YENI bir genesis halkasi yaziliyor ve o halkanin
        yuku TAHRIF EDILMIS dosyalarin SHA'larini kapsiyor -> tahrif MESRU bir
        zincirle KALICI temize cikiyor. Yani kapiyi duzeltmek yetmez; YAZMA tarafi
        da durmalidir. Bu bir kapi hukmu degil KOMUT davranisi oldugu icin kapi
        mutanti olarak yazilamaz: kapi mutanti sabotajda bile ISIRIYOR (olculdu),
        cunku kapi zaten 'zincir YOK' diyor — yani sinifi OLCMUYOR."""
        hd = _hdir(hedef)
        kp = os.path.join(hedef, "KONULAR.md")
        if not os.path.isfile(kp):
            raise MutantKurulamadi("KONULAR.md yok")
        with open(kp, "a", encoding="utf-8", newline="\n") as f:
            f.write("| kacak | beyansiz eklendi |\n")
        zp = os.path.join(hd, "_ZINCIR.jsonl")
        sonuc = []
        for ad, hazirla in (("SILINDI", lambda: os.remove(zp)),
                            ("0-BAYT", lambda: open(zp, "w").close())):
            yedek = oku(zp) if os.path.isfile(zp) else None
            hazirla()
            k1, c1 = _komut(hedef, "muhur", "aklama mutanti icin muhurleme denemesi")
            k2, c2 = _komut(hedef, "kur")
            # ASIL OLCUT cikis kodu DEGIL: "aklama denemelerinden SONRA tahrif hala
            # gorunuyor mu". Komut baska bir nedenle de dusebilir; onemli olan
            # KONULAR.md tahrifinin mesru bir zincirle temize CIKMAMIS olmasidir.
            k3, c3 = _kapi_metni(hedef)
            engellendi = (k3 != 0)
            sonuc.append((ad, engellendi, k1, k2, k3))
            if yedek is not None:
                yaz(zp, yedek)
        ok = all(e for _, e, _, _, _ in sonuc)
        return ok, 0 if ok else 1, " · ".join(
            "%s: tahrif %s (muhur=%d kur=%d kapi-sonrasi=%d)"
            % (a, "gorunur kaldi" if e else "AKLANDI", x, yy, z) for a, e, x, yy, z in sonuc)

    def k_devir(hedef, tmp):
        """M-DEVIR — IC DENETIM (B-1): `rm .hafizarc` + `devral` ile yeniden capalama.

        Bu ENGELLENEMEZ (yazma erisimi olan her capayi silebilir) ama GIZLENEMEZ
        olmalidir. Olculen: (a) arac onceki kurulum izini TUM AGACTA buluyor mu,
        (b) yeniden capalamayi CANLI HAFIZAYA kalici olarak yaziyor mu, (c) o kayit
        CIPAYA girmis mi (silinmesi H1 'KAYIP' versin), (d) GENESIS halkasinda mi.
        Uc ayri kilik denenir: dizini sil · dizini tasi · hicbir defteri silme."""
        # ON KOSUL: iz aranabilmesi icin projenin EN AZ BIR KEZ derlenmis olmasi gerek
        # (canli hafizadaki blok kaynak= alanlari izin son kalesi). Hic derlenmemis bir
        # projede `rm -rf` sonrasi geriye iz KALMAZ — bu bir KAPI KORLUGU DEGIL, test
        # on-kosulunun saglanmamasidir ve OYLE raporlanir.
        _canli_metin = oku(_canli(hedef)) if os.path.isfile(_canli(hedef)) else ""
        if not re.search(r'kaynak="[^"]*/gunluk/', _canli_metin):
            raise MutantKurulamadi("proje hic derlenmemis — canli hafizada blok kaynagi yok")
        sonuc = []
        for ad, hazirla in (("rm -rf", "sil"), ("mv", "tasi"), ("dokunma", None)):
            alt = os.path.join(tmp, "d_" + ad.replace(" ", "").replace("-", ""))
            shutil.copytree(hedef, alt)
            r2 = rc_oku(alt)
            y2 = Y(alt, r2)
            if hazirla == "sil":
                _gecici_sil(y2.h)
            elif hazirla == "tasi":
                shutil.move(y2.h, y2.h + "_yedek")
            os.remove(os.path.join(alt, RC_AD))
            k1, c1 = _devral_kos(alt, r2)
            canli = oku(os.path.join(alt, r2["canli"])) if os.path.isfile(
                os.path.join(alt, r2["canli"])) else ""
            r3 = rc_oku(alt) if os.path.isfile(os.path.join(alt, RC_AD)) else None
            snap = ""
            if r3:
                y3 = Y(alt, r3)
                if os.path.isfile(y3.snap):
                    snap = oku(y3.snap)
            gorunur = ("ONCEKI KURULUM IZI" in c1) and ("CAPA DEVRI" in canli) \
                      and ("CAPA DEVRI" in snap)
            sonuc.append((ad, gorunur))
        ok = all(g for _, g in sonuc)
        return ok, 0 if ok else 1, " · ".join(
            "%s: %s" % (a, "kayda gecti" if g else "GIZLENDI") for a, g in sonuc)

    def k_kilit(hedef, tmp):
        """M-KILIT — B-5: `kilit_birak` BASKASININ kilidini siliyor mu?

        DIKKAT — ilk yazdigim hali SAHTE ISIRIYORDU: yalnizca alt-surecte `muhur`
        kosuyordu, o da kilidi hic ALAMADIGI icin `kilit_birak`'in sahiplik dali
        HIC CALISMIYORDU. Sabotaj testinde (sahiplik kontrolu 'if False' yapilarak)
        mutant yine ISIRDI dedi -> yani sinifi olcmuyordu. Bu, aracin kendi
        'kor kapinin kor mutanti' dersinin test tarafindaki hali. Duzeltilmis hali
        yarisi GERCEKTEN kurar: A kilidi ALIR, B devralir, A cikar."""
        hd = _hdir(hedef)
        kp = os.path.join(hd, ".kilit")
        r2 = rc_oku(hedef)
        y2 = Y(hedef, r2)
        eski_kilit = KILIT[0]
        try:
            KILIT[0] = None
            kilit_al(y2)                                    # A kilidi ALDI
            yaz(kp, "pid=999999 · B surecinin kilidi · komut: derle\n")   # B devraldi
            once = oku(kp)
            kilit_birak()                                   # A cikiyor
            korundu = os.path.isfile(kp) and oku(kp) == once
            # (b) A KENDI kilidini birakabiliyor mu? (asiri koruma regresyonu)
            KILIT[0] = None
            if os.path.isfile(kp):
                os.remove(kp)
            kendi = kilit_al(y2)
            kilit_birak()
            kendini_birakti = not os.path.exists(kendi)
        finally:
            KILIT[0] = eski_kilit
        # (c) mesgul kilitte BAYAT/YASIYOR tanisi veriliyor mu?
        yaz(kp, "pid=999999 · B surecinin kilidi · komut: derle\n")
        k1, c1 = _komut(hedef, "muhur", "kilit sahipligi mutanti icin muhur denemesi")
        durdu = (k1 != 0) and ("BASKA BIR YAZMA ISLEMI SURUYOR" in c1)
        tani = ("BAYAT" in c1) or ("YASIYOR" in c1) or ("OLCULEMEDI" in c1)
        ok = korundu and kendini_birakti and durdu and tani
        return ok, 0 if ok else 1, (
            "B'nin kilidi korundu=%s · A kendi kilidini birakti=%s · mesgulde durdu=%s "
            "· tani=%s\n%s" % (korundu, kendini_birakti, durdu, tani, c1[:300]))

    def k_kilit_kapsam(hedef, tmp):
        """M-KILITK — A-1: kilit KAPSAMI. `kur` ve `devral` kilidi aliyor mu?

        NEDEN AYRI BIR SINAMA: M-KILIT kilidin SAHIPLIGINI olcer (baskasininkini
        siliyor muyuz). Bu ise KAPSAMI olcer (kilidi alan komut kumesi dogru mu).
        v2.4'te `devral`a CANLI HAFIZAYA yazan yeni bir yol eklendi (CAPA DEVRI
        blogu) ve o yol kilit disiplininin DISINDA birakildi — yani sahiplik
        derinlestirilirken kapsam denetlenmedi. Bu, aracin kendi doktrininin
        ihlali: 'bir sinif tek tek yuzeyler sarilarak degil, SINIRDA kapanir'.

        Olculen: baskasina ait bir kilit dururken (a) `devral` DURUYOR mu ve canli
        hafizayi DEGISTIRMIYOR mu, (b) `kur` DURUYOR mu. Ikisi de yazan komuttur."""
        sonuc = []
        # (a) devral — .hafizarc'i silip yetim v2 uzerinde kosulur (mesru devir yolu)
        alt = os.path.join(tmp, "kk_devral")
        shutil.copytree(hedef, alt)
        r2 = rc_oku(alt); y2 = Y(alt, r2)
        os.makedirs(y2.h, exist_ok=True)
        os.remove(os.path.join(alt, RC_AD))
        yaz(os.path.join(y2.h, ".kilit"),
            "pid=999999 · BASKA surecin kilidi · komut: derle\n")
        cp = os.path.join(alt, r2["canli"])
        once = sha_dosya(cp) if os.path.isfile(cp) else ""
        k1, c1 = _devral_kos(alt, r2, "BASKA BIR YAZMA ISLEMI SURUYOR")
        sonra = sha_dosya(cp) if os.path.isfile(cp) else ""
        d_durdu = (k1 != 0) and ("BASKA BIR YAZMA ISLEMI SURUYOR" in c1)
        d_yazmadi = (once == sonra)
        sonuc.append(("devral", d_durdu and d_yazmadi,
                      "exit=%d durdu=%s canli degismedi=%s" % (k1, d_durdu, d_yazmadi)))
        # (b) kur — kurulu proje uzerinde idempotent tazeleme de YAZAR
        alt2 = os.path.join(tmp, "kk_kur")
        shutil.copytree(hedef, alt2)
        r3 = rc_oku(alt2); y3 = Y(alt2, r3)
        os.makedirs(y3.h, exist_ok=True)
        yaz(os.path.join(y3.h, ".kilit"),
            "pid=999999 · BASKA surecin kilidi · komut: derle\n")
        k2, c2 = _komut(alt2, "kur")
        k_durdu = (k2 != 0) and ("BASKA BIR YAZMA ISLEMI SURUYOR" in c2)
        sonuc.append(("kur", k_durdu, "exit=%d durdu=%s" % (k2, k_durdu)))
        ok = all(g for _, g, _ in sonuc)
        return ok, 0 if ok else 1, " · ".join("%s: %s" % (a, d) for a, _, d in sonuc)

    def _canli(h):
        return os.path.join(h, rc["canli"])

    def _hdir(h):
        """Mutant kopyasindaki HAFIZA DIZINI — rc'den okunur.
        (Devralinan projede burasi 'arsiv/hafiza/v2'dir; sabit yazmak mutanti KOR yapar.
         Bu bizzat olculdu: M-H0 ve M-H6 devralinmis projede kacti.)"""
        r2 = json.loads(oku(os.path.join(h, RC_AD)))
        return os.path.join(h, *r2.get("hafiza_dizini", "arsiv/hafiza").split("/"))

    def m_h0(h):
        p = os.path.join(_hdir(h), "_KAYNAK.md")
        yaz(p, oku(p) + "\nSNAPSHOT KURCALANDI\n")

    def _canli_kova_satiri(h):
        """Snapshot'ta CANLI kovasinda olan ve HALEN canlida duran bir satir sec.
        Sabit baslik aramak KIRILGANDI (emoji/devir projelerinde StopIteration)."""
        hd = _hdir(h)
        kv = json.loads(oku(os.path.join(hd, "_KOVA.json")))["satirlar"]
        snap = satirlar(os.path.join(hd, "_KAYNAK.md"))
        canli = satirlar(_canli(h))
        canli_set = set(norm(x) for x in canli)
        for i, k in sorted(kv.items(), key=lambda x: int(x[0])):
            idx = int(i) - 1
            if not (0 <= idx < len(snap)) or not str(k).startswith("CANLI"):
                continue
            s = norm(snap[idx])
            if not anlamli(s) or "<!--" in s:
                continue
            if s in canli_set:
                return next(j for j, x in enumerate(canli) if norm(x) == s), canli
        raise MutantKurulamadi("CANLI kovasinda canlida duran uygun satir bulunamadi")

    def m_h1(h):
        idx, L = _canli_kova_satiri(h)
        yaz(_canli(h), "\n".join(L[:idx] + L[idx + 1:]))

    def m_kova(h):
        idx, L = _canli_kova_satiri(h)
        ar = os.path.join(_hdir(h), "HAFIZA_01.md")
        if not os.path.isfile(ar):
            adaylar = [f for f in os.listdir(_hdir(h)) if re.match(r"^HAFIZA_.*\.md$", f)]
            if not adaylar:
                raise MutantKurulamadi("hedef arsiv dosyasi yok")
            ar = os.path.join(_hdir(h), sorted(adaylar)[-1])
        with open(ar, "a", encoding="utf-8") as f:
            f.write("\n" + L[idx] + "\n")          # arsive KOYULDU ama BEYAN EDILMEDI
        yaz(_canli(h), "\n".join(L[:idx] + L[idx + 1:]))

    def m_h2(h):
        with open(_canli(h), "a", encoding="utf-8") as f:
            f.write("\n" + ("dolgu satiri " * 12 + "\n") * 5000)

    def m_h3(h):
        L = satirlar(_canli(h))
        hedef = None
        for b in rc["zorunlu_bolumler"]:
            if any(x.startswith("#") and bas_eslesir(x, b) for x in L):
                hedef = b; break
        if hedef is None:
            raise MutantKurulamadi("silinecek zorunlu bolum bulunamadi")
        yaz(_canli(h), "\n".join(s for s in L if not (s.startswith("#") and bas_eslesir(s, hedef))))

    def m_h4(h):
        with open(_canli(h), "a", encoding="utf-8") as f:
            f.write("\n- bkz `belgeler/ZZ_mutant_asla_var_olmayan_9f3a.md`\n")

    def m_h6(h):
        yaz(os.path.join(_hdir(h), "HAFIZA_99_HAYALET.md"), "# hayalet arsiv\n")

    def m_h7(h):
        L = satirlar(_canli(h))
        i = None
        for b in rc["zorunlu_bolumler"]:
            if any(bas_eslesir(b, x) for x in rc["kural_evi_bolumleri"]):
                continue
            j, _ = _bolum_araligi(L, b)
            if j is not None:
                i = j; break
        if i is None:
            raise MutantKurulamadi("kural evi DISINDA bir bolum bulunamadi")
        L.insert(i + 1, "> **PAZARLIKSIZ:** bu kural yanlis evde yasiyor.")
        yaz(_canli(h), "\n".join(L))

    def m_h10(h):
        L = satirlar(_canli(h))
        Lk = kod_disi(L)                  # Y-8: ornek satir gercek blok sayilmasin
        mevcut = None
        for k, s in enumerate(Lk):
            m0 = BLOK_BAS.search(s)
            if m0 and oznitelik_coz(m0.group(1)).get("konu"):
                mevcut = oznitelik_coz(m0.group(1))["konu"]; break
        if mevcut is None:
            raise MutantKurulamadi("canlida hic bloklu konu yok (bloklastir kosulmamis)")
        blok = ['<!-- blok konu="%s" guncel="%s" kaynak="-" -->' % (mevcut, bugun()),
                "- ikinci blok (ayni konu) — sikistirma kirilmali", "<!-- /blok -->"]
        yaz(_canli(h), "\n".join(L + [""] + blok))

    def m_h11(h):
        """IC DENETIM (B-3): sabit `0009` yaziliyordu. Projede zaten 8 karar varsa bu
        numara BOSLUGU DOLDURUYOR, hicbir kusur kurulmuyor ve `isir` bunu 'kacan mutant'
        sanip SAHTE 'KAPI KOR' + exit 1 veriyordu. Yani aracin kendi kanit mekanizmasi
        PROJE DURUMUNA bagliydi. Numara artik mevcut en buyugun IKI fazlasi: her zaman
        gercek bir bosluk."""
        d = os.path.join(h, "kararlar")
        os.makedirs(d, exist_ok=True)
        mevcut = [int(m.group(1)) for f in os.listdir(d)
                  for m in [re.match(r"^(\d{4})-", f)] if m]
        no = (max(mevcut) if mevcut else 0) + 2
        yaz(os.path.join(d, "%04d-numara-boslugu.md" % no),
            "---\nno: %04d\nbaslik: bosluk\ndurum: onerildi\ntarih: %s\nkonu: test\n"
            "yerini-aldigi: -\nyerine-gecen: -\n---\n\ngovde\n" % (no, bugun()))

    def m_h12(h):
        t = oku(_canli(h))
        yaz(_canli(h), re.sub(r"(Son g[uü]ncelleme:\s*)\S+", r"\g<1>2000-01-01", t, count=1))

    def m_h13(h):
        os.remove(os.path.join(h, "SAKLAMA_PLANI.md"))

    def m_h1b(h):
        """FABLE BULGU 1 mutanti: baseline-SONRASI eklenmis bir blogu sil."""
        L = satirlar(_canli(h))
        Lk = kod_disi(L)                  # Y-8
        bas = None
        for i, s in enumerate(Lk):
            m0 = BLOK_BAS.search(s)
            if m0 and "kaynak=\"arsiv" in s:
                bas = i; break
        if bas is None:
            raise MutantKurulamadi("derle ile eklenmis blok yok (once derle kosulmali)")
        son = bas
        while son < len(L) and not BLOK_SON.search(Lk[son]):
            son += 1
        yaz(_canli(h), "\n".join(L[:bas] + L[son + 1:]))

    def m_h0d(h):
        """M-H0d — FABLE 3. TUR · B-1: zinciri 0 BAYTA indir + bir defteri tahrif et.
        v2.3.0'da bu, kapiyi YESIL yapiyordu (bos zincir -> defter-SHA kontrolu
        tumden atlaniyordu) ve HICBIR MUTANT bu sinifi olcmuyordu: kor kapinin
        kor mutanti. Simdi H0 ISIRMALI."""
        kp = os.path.join(h, "KONULAR.md")
        if not os.path.isfile(kp):
            raise MutantKurulamadi("KONULAR.md yok")
        with open(kp, "a", encoding="utf-8", newline="\n") as f:
            f.write("| kacak | beyansiz eklendi |\n")
        open(os.path.join(_hdir(h), "_ZINCIR.jsonl"), "w").close()

    def m_h0t(h):
        """M-H0t — FABLE 3. TUR · B-11: son halkanin zaman damgasini GELECEGE al ve
        hash'i YENIDEN HESAPLA (yani hash denetiminden gecsin). Zaman mesruiyeti
        olculmuyorsa bu tahrif H0'dan sessizce gecerdi."""
        zp = os.path.join(_hdir(h), "_ZINCIR.jsonl")
        kayitlar = [json.loads(x) for x in oku(zp).split("\n") if x.strip()]
        if not kayitlar:
            raise MutantKurulamadi("zincir bos")
        k = kayitlar[-1]
        k["t"] = "2099-01-01T00:00:00"
        govde = {kk: vv for kk, vv in k.items() if kk != "halka"}
        k["halka"] = sha(k["onceki"] + json.dumps(govde, sort_keys=True, ensure_ascii=False))
        yaz(zp, "\n".join(json.dumps(x, ensure_ascii=False) for x in kayitlar) + "\n")

    def m_h0b(h):
        """FABLE BULGU 2 mutanti: zincir kaydinin GEREKCE/tarih alanini tahrif et."""
        zp = os.path.join(_hdir(h), "_ZINCIR.jsonl")
        kayitlar = [json.loads(x) for x in oku(zp).split("\n") if x.strip()]
        if not kayitlar:
            raise MutantKurulamadi("zincir bos")
        kayitlar[-1]["gerekce"] = "TAHRIF EDILMIS"
        kayitlar[-1]["t"] = "1999-01-01T00:00:00"
        yaz(zp, "\n".join(json.dumps(k, ensure_ascii=False) for k in kayitlar) + "\n")

    def m_h10b(h):
        """FABLE BULGU 6 mutanti: kapanmamis blok."""
        with open(_canli(h), "a", encoding="utf-8") as f:
            f.write('\n<!-- blok konu="genel-durum" guncel="%s" kaynak="-" -->\n- kapanmadi\n'
                    % bugun())

    def m_h12b(h):
        """FABLE BULGU 8 mutanti: GELECEK tarih (iki tazelik kapisini birden susturuyordu)."""
        cp = os.path.join(h, rc["canli"])
        L2 = satirlar(cp)
        for k, s in enumerate(L2):
            if "Son g" in s and "ncelleme" in s:
                L2[k] = tarih_damgasini_guncelle(s, "2099-01-01"); break
        yaz(cp, "\n".join(L2))

    def m_h4b(h):
        """FABLE BULGU 4 mutanti: TURKCE adli olu baglanti."""
        with open(_canli(h), "a", encoding="utf-8") as f:
            f.write("\n- bkz `belgeler/müşteri_görüşme_kaydı.md`\n")

    def m_h14(h):
        # proje dosyasi bugun degisti ama hafiza 10 gun once guncellenmis
        yaz(os.path.join(h, "yeni_calisma.txt"), "bugun uretilmis bir proje dosyasi\n")
        gecmis = (_dt.date.today() - _dt.timedelta(days=10)).isoformat()
        cp = os.path.join(h, rc["canli"])
        satir_listesi = satirlar(cp)
        for k, s in enumerate(satir_listesi):
            if "Son g" in s and "ncelleme" in s:
                satir_listesi[k] = "> Son guncelleme: " + gecmis
                break
        yaz(cp, "\n".join(satir_listesi))

    def m_h5(h):
        rp = os.path.join(h, RC_AD)
        c = json.loads(oku(rp)); c["kanonik_artefakt"] = "prototip_v[0-9.]+[.]html"
        yaz(rp, json.dumps(c, ensure_ascii=False, indent=2) + "\n")
        L = satirlar(_canli(h))
        i, _ = _bolum_araligi(L, "## GUNCEL DURUM")
        L.insert(i + 1, "- aktif surum prototip_v0.49.html; onceki prototip_v0.48.html")
        yaz(_canli(h), "\n".join(L))

    # --------- v2.2.0 mutantlari: ikinci denetim turunun (Y-*) her kapisi icin ayri ------
    # ILKE (denetcinin kendi sarti): bir duzeltme "kapandi" sayilmaz, ayri mutanti ISIRANA
    # kadar. Ve bir mutantin ISIRMASI YALNIZ o satiri kanitlar — sinifi degil.

    def m_h15a(h):
        """Y-5: kural_isaretleri BOSALTILDI -> H7 ve emekli korumasi FIILEN kapali."""
        rp = os.path.join(h, RC_AD)
        c = json.loads(oku(rp)); c["kural_isaretleri"] = []
        yaz(rp, json.dumps(c, ensure_ascii=False, indent=2) + "\n")

    def m_h15b(h):
        """Y-5: tavan_kb sisirildi -> H2 fiilen kapali."""
        rp = os.path.join(h, RC_AD)
        c = json.loads(oku(rp)); c["tavan_kb"] = 99999
        yaz(rp, json.dumps(c, ensure_ascii=False, indent=2) + "\n")

    def m_h15c(h):
        """Y-5: KONULAR.md silindi -> H10'un konu-sozlugu yarisi olcmuyor."""
        kp = os.path.join(h, "KONULAR.md")
        if not os.path.isfile(kp):
            raise MutantKurulamadi("KONULAR.md zaten yok")
        os.remove(kp)

    def m_h0c(h):
        """Y-5: POLITIKA dosyasi (.hafizarc) MUHURSUZ degisti -> zincir yuku gormeli.
        (Once zincir yuku yalniz defterleri kapsiyordu; politika sessizce gevsetilebiliyordu.)"""
        rp = os.path.join(h, RC_AD)
        c = json.loads(oku(rp)); c["bayatlik_gun"] = 3650
        yaz(rp, json.dumps(c, ensure_ascii=False, indent=2) + "\n")

    def m_h7b(h):
        """Y-6: 'ASLA' isaretli kural rotasyona giren bolumde -> H7 olcmeli."""
        L = satirlar(_canli(h))
        i, _ = _bolum_araligi(L, "## GUNCEL DURUM")
        if i is None:
            raise MutantKurulamadi("## GUNCEL DURUM bolumu yok")
        L.insert(i + 1, "- ASLA gercek MEB sorusu uygulamaya gomulmez.")
        yaz(_canli(h), "\n".join(L))

    def m_h10c(h):
        """Y-8'in ACTIGI kapiyi kapatan mutant: kapanmamis kod citi butun bloklari
        olcum disi birakirdi. H10 bunu gormeli (kor kapi birakmiyoruz)."""
        L = satirlar(_canli(h))
        i, _ = _bolum_araligi(L, "## GUNCEL DURUM")
        if i is None:
            raise MutantKurulamadi("## GUNCEL DURUM bolumu yok")
        L.insert(i + 1, "```")
        yaz(_canli(h), "\n".join(L))

    def m_h10d(h):
        """BAGIMSIZ DENETIM 1. TUR'UN TAM SINIFI: ayni konuda IKINCI bir blok eklenir,
        sonra biri KOD CITI icine alinarak gizlenir. Boylece H10'un olctugu 'bir konu
        icin tek blok' kurali SESSIZCE delinmis olur — kapi bunu gormeliydi, gormuyordu.
        (Tek basina gizlenmis bir blok VERI KAYBI degildir ve OLCULEMEDI sayilir;
         TEHLIKELI olan CAKISMADIR. Mutant tam da o sinifi sinar.)"""
        L = satirlar(_canli(h))
        Lk = kod_disi(L)
        ilk = next((i for i, s in enumerate(Lk) if BLOK_BAS.search(s)), None)
        if ilk is None:
            raise MutantKurulamadi("gizlenecek gercek blok bulunamadi")
        konu = oznitelik_coz(BLOK_BAS.search(Lk[ilk]).group(1)).get("konu")
        if not konu:
            raise MutantKurulamadi("blogun konusu yok")
        son = next((i for i in range(ilk + 1, len(Lk)) if BLOK_SON.search(Lk[i])), None)
        if son is None:
            raise MutantKurulamadi("blok kapanisi bulunamadi")
        ikizi = ['<!-- blok konu="%s" guncel="%s" kaynak="-" -->' % (konu, bugun()),
                 "- gizlenmis ikinci blok (konu tekilligi sessizce delinir)", "<!-- /blok -->"]
        yaz(_canli(h), "\n".join(L + [""] + ["```"] + ikizi + ["```"]))

    def m_h14b(h):
        """BAGIMSIZ DENETIM: H14'un GIT KOLU hic sinanmiyordu (mutant kopyasina .git
        alinmiyor) — bugunun en riskli degisikligi sifir mutant kapsamiyla giriyordu.
        Ustelik TURKCE ADLI dosyada kor kaldigi da boyle kacmisti. Mutant kopya icinde
        TAZE bir depo kurup TURKCE adli, COMMITLENMEMIS bir degisiklik birakiyoruz."""
        if not shutil.which("git"):
            raise MutantKurulamadi("git yok")
        ort = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        def g(*args):
            return subprocess.run(_git_hooksuz(h) + list(args), capture_output=True, env=ort)
        if g("init", "-q").returncode != 0:
            raise MutantKurulamadi("git init basarisiz")
        g("config", "user.email", "t@t"); g("config", "user.name", "t")
        yaz(os.path.join(h, "çalışma_notları.md"), "ilk icerik\n")
        g("add", "-A")
        if g("commit", "-q", "-m", "ilk").returncode != 0:
            raise MutantKurulamadi("git commit basarisiz")
        # commit'i geriye al, sonra COMMITLENMEMIS bir degisiklik birak
        eski = (_dt.datetime.now() - _dt.timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S")
        subprocess.run(_git_hooksuz(h) + ["commit", "-q", "--amend", "--no-edit", "--date=" + eski],
                       capture_output=True,
                       env=dict(ort, GIT_AUTHOR_DATE=eski, GIT_COMMITTER_DATE=eski))
        yaz(os.path.join(h, "çalışma_notları.md"), "ilk icerik\nBUGUN eklendi, commit YOK\n")
        # hafizayi 60 gun geriye cek: proje BUGUN ilerledi, hafiza ilerlemedi
        gecmis = (_dt.date.today() - _dt.timedelta(days=60)).isoformat()
        cp = _canli(h)
        yaz(cp, "\n".join(tarih_damgasini_guncelle(s, gecmis) if s.startswith("> Son g") else s
                          for s in satirlar(cp)))

    def m_h8b(h):
        """BAGIMSIZ DENETIM 5. TUR (YUKSEK): korunan blogu TAHRIF edip dosyanin BASINA
        bozulmamis bir KOPYA koymak H8'i tamamen atlatiyordu — kapi YESIL kaliyor,
        tahrif edilmis kural dosyada duruyordu. M-H8 yalniz DOGRUDAN tahrifi siniyordu;
        SINIF acikti. Bu mutant sahte-kopya sinifini sinar."""
        kp = os.path.join(h, "CLAUDE.md")
        yaz(kp, oku(kp) + "\n<!--KORU:BAS-->\nkorunan protokol satiri\n<!--KORU:SON-->\n")
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__), "korunan",
                            "--kok=" + h, "--dosya=CLAUDE.md", "--bas=<!--KORU:BAS-->",
                            "--son=<!--KORU:SON-->", "--gerekce=sahte kopya sinamasi icin koruma"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if r.returncode != 0:
            raise MutantKurulamadi(r.stderr.strip()[:120])
        t = oku(kp).replace("korunan protokol satiri", "SESSIZCE DEGISTIRILDI")
        # ...ve BASA bozulmamis bir KOPYA koy (eski surumde bu H8'i susturuyordu)
        yaz(kp, "<!--KORU:BAS-->\nkorunan protokol satiri\n<!--KORU:SON-->\n" + t)

    def m_h8(h):
        kp = os.path.join(h, "CLAUDE.md")
        yaz(kp, oku(kp) + "\n<!--KORU:BAS-->\nkorunan protokol satiri\n<!--KORU:SON-->\n")
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__), "korunan",
                            "--kok=" + h, "--dosya=CLAUDE.md", "--bas=<!--KORU:BAS-->",
                            "--son=<!--KORU:SON-->", "--gerekce=isirma sinamasi icin korunan blok"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if r.returncode != 0:
            raise RuntimeError(r.stderr)
        yaz(kp, oku(kp).replace("korunan protokol satiri", "SESSIZCE DEGISTIRILDI"))

    # ---- ISIR: H1 EKSEN MUTANTLARI (KALEM 2, besli-paket/IS_EMRI_H1_ISIR_SIKB.md, 28 Eyl 2026)
    # Olculdu (faz0/sabotaj.py, motor 559E830A): H1'in alti fail() cagrisinin ALTISI
    # da `isir` icin KAPSAMSIZDI. Senaryolar faz0/h1_kapsam_mutanti.py kollarindan
    # (K1-K4, K6) alindi ama GERCEK projeye tasinabilir yazildi: sabit sablon satiri
    # ARANMAZ, satirlar snapshot/canliden dinamik secilir; on kosul yoksa
    # MutantKurulamadi (sahte ISIRDI yok). Kopyada `.git` ve muhur YOK: defter
    # duzenleyen kollar bir [H0] yan bulgusu da uretir — eslesme `[H1]` + eksen
    # parcasi istedigi icin hukmu etkilemez, yan bulgu olarak raporlanir.

    def _canli_sonuna_yaz(h, satir):
        with open(_canli(h), "a", encoding="utf-8", newline="\n") as f:
            f.write("\n" + satir + "\n")

    def _uretilen_disi(L):
        """(indeks, satir) — v2 arsiv dizini alt blogu (URETILEN, H1 muhasebesinin
        DISI) atlanir; `_uretilen_haric` ile AYNI sinir, yalniz indeks korunur."""
        ic = False
        for j, s in enumerate(L):
            d = s.strip()
            if d in (V2BAS, V2SON):
                ic = (d == V2BAS)
                continue
            if not ic:
                yield j, s

    def _h1_icerik_satiri(h):
        """Snapshot'ta ve canlida BIRER kez gecen, uretilen blogun DISINDAKI,
        baslik/alinti/blok isareti OLMAYAN bir icerik satiri.
        Doner: (canli indeksi, canli satirlari, snapshot satirlari, snapshot indeksi)."""
        sp = os.path.join(_hdir(h), "_KAYNAK.md")
        if not os.path.isfile(sp):
            raise MutantKurulamadi("snapshot (_KAYNAK.md) yok")
        snapL = satirlar(sp)
        L = satirlar(_canli(h))
        snap = [(i, norm(s)) for i, s in _uretilen_disi(snapL)]
        canli = [(j, norm(s)) for j, s in _uretilen_disi(L)]
        sn = cok_kume([t for _, t in snap])
        cn = cok_kume([t for _, t in canli])
        for j, t in canli:
            d = t.strip()
            if len(d) < 20 or d.startswith(("#", ">", "<!--", ";;")):
                continue
            if sn.get(t) == 1 and cn.get(t) == 1:
                return j, L, snapL, next(i for i, x in snap if x == t)
        raise MutantKurulamadi("snapshot'ta ve canlida birer kez gecen icerik satiri yok")

    def _duzeltme_ekle(h, kayit):
        """_DUZELTMELER.json'a kayit EKLER; projenin mevcut beyanlari korunur."""
        p = os.path.join(_hdir(h), "_DUZELTMELER.json")
        d = defter_yukle(p, {"duzeltmeler": []})
        if not isinstance(d.setdefault("duzeltmeler", []), list):
            raise MutantKurulamadi("_DUZELTMELER.json: 'duzeltmeler' liste degil")
        d["duzeltmeler"].append(kayit)
        yaz(p, json.dumps(d, ensure_ascii=False, indent=2) + "\n")

    def m_h1d(h):
        """M-H1d — eksen 'sahte duzeltme' (K1): kaynagi snapshot'ta OLMAYAN bir
        DUZELTME beyan edilir (gerekce yeterli). 'yeni' satiri canliya da konur ki
        KAYIP dogmasin; satir no snapshot'un DISINDA (kova beklentisi degismez)."""
        sp = os.path.join(_hdir(h), "_KAYNAK.md")
        if not os.path.isfile(sp):
            raise MutantKurulamadi("snapshot (_KAYNAK.md) yok")
        snapL = satirlar(sp)
        eski = "- isir M-H1d: bu satir snapshot'ta hic yok"
        if norm(eski) in set(norm(s) for s in snapL):
            raise MutantKurulamadi("sahte kaynak satiri snapshot'ta VAR")
        yeni = "- isir M-H1d: sahte duzeltmeyle gelen satir"
        _canli_sonuna_yaz(h, yeni)
        _duzeltme_ekle(h, {"satir": len(snapL) + 1, "eski": eski, "yeni": yeni,
                           "gerekce": "isir sinamasi: sahte duzeltme beyani"})

    def m_h1g(h):
        """M-H1g — eksen 'gerekcesiz duzeltme' (K2): GERCEK bir duzeltme (canlida
        yapildi, snapshot satir no'su dogru) gerekcesi 10 karakterden KISA beyan
        edilir. Kaynak snapshot'ta VAR, yeni satir canlida VAR -> KAYIP dogmaz."""
        j, L, snapL, i = _h1_icerik_satiri(h)
        yeni = L[j].rstrip() + " (isir M-H1g duzeltmesi)"
        L[j] = yeni
        yaz(_canli(h), "\n".join(L))
        _duzeltme_ekle(h, {"satir": i + 1, "eski": snapL[i], "yeni": yeni, "gerekce": "kisa"})

    def m_h1y(h):
        """M-H1y — eksen 'YENI zaten var' (K3, kayip maskeleme): snapshot'ta ZATEN
        olan bir satir _YENI_SATIRLAR.txt'ye 'YENI' diye beyan edilir; ikinci kopyasi
        canliya da konur ki sayim dengede kalsin (KAYIP dogmasin)."""
        j, L, _snapL, _i = _h1_icerik_satiri(h)
        _canli_sonuna_yaz(h, L[j])
        p = os.path.join(_hdir(h), "_YENI_SATIRLAR.txt")
        mevcut = oku(p) if os.path.isfile(p) else ""
        if mevcut and not mevcut.endswith("\n"):
            mevcut += "\n"
        yaz(p, mevcut + norm(L[j]) + "\n")

    def m_h1o(h):
        """M-H1o — eksen 'okunamayan arsiv' (K4): gecersiz UTF-8 bir arsiv dosyasi.
        Ad CAKISMAZ (HAFIZA_ZZ_ISIR.md; zaten varsa KURULAMADI). Canlida uretilen
        dizin alt blogu varsa ad oraya yazilir ki H6 yan bulgusu dogmasin."""
        hd = _hdir(h)
        ad = "HAFIZA_ZZ_ISIR.md"
        p = os.path.join(hd, ad)
        if not os.path.isdir(hd) or os.path.lexists(p):
            raise MutantKurulamadi("hafiza dizini yok ya da %s zaten var" % ad)
        with open(p, "wb") as f:
            f.write(b"\xff\xfe isir M-H1o bozuk arsiv \xfa\n")
        L = satirlar(_canli(h))
        son = [j for j, s in enumerate(L) if s.strip() == V2SON]
        if son:
            L.insert(son[0], "- `%s` - okunamayan arsiv (isir M-H1o)" % ad)
            yaz(_canli(h), "\n".join(L))

    def m_h1s(h):
        """M-H1s — eksen 'beyansiz ekleme' (K6): canliya beyansiz satir; bu mutant
        `siki=True` ile kosar (asagidaki secenek tablosu). ON KOSUL: temiz kopya
        `kapi --siki` altinda bu eksenin cumlesini ZATEN basmamali — basiyorsa
        mutant ayirt edemez (sahte ISIRDI olurdu) -> KURULAMADI."""
        _k0, c0 = _kapi_metni(h, True)
        if "BEYANSIZ EKLENMIS" in c0:
            raise MutantKurulamadi("temiz kopya --siki altinda eksen-6 cumlesi ZATEN basiliyor")
        _canli_sonuna_yaz(h, "- isir M-H1s: beyansiz eklenen satir")

    # ---- ISIR: H11 EKSEN MUTANTLARI (besli-paket/IS_EMRI_H11_ISIR.md, 28 Eyl 2026)
    # Olculdu (faz0/sabotaj.py bayraksiz, motor 635FF6E3): H11'in 11 fail()'inden
    # YALNIZ numara boslugu KAPSAMLIYDI. Hepsi ayni etiketi basar; ayrisma ANCAK eksen
    # parcasiyla olur (SIK B kalibi, yeni tasarim yok). Her mutant YALNIZ kendi eksenini
    # kurar: yeni karar numaralari projenin H11'e gorunen EN BUYUK numarasinin hemen
    # ARDINDAN gelir (bosluk dogmaz), mevcut kararlara dokunulmaz (B-3 dersi: sabit
    # numara projedeki boslugu doldurup SAHTE KAPI KOR uretmisti). Var olmayan hedef
    # SABIT 9999'dur ki parca sabit kalsin; projede 9999 VARSA -> KURULAMADI.
    # KACINILMAZ ORTUSME (beyan): numara TEKRARI siralamada 1..n dizisini her zaman
    # kirar, yani M-H11t numara BOSLUGUNU da basar; eslesme parcayla oldugu icin
    # kosegen ayrisir (sabotaj.py ile olculur).
    _H11_YOK = 9999

    def _h11_yeni(h, adet, yok_sart=False):
        """(kararlar dizini, ardisik `adet` yeni numara). Numara kumesi `adr_listesi`
        ile AYNI ad desenidir (H11'in gordugu kume). 4 hane asilamaz; `yok_sart`
        verilirse 9999 hem projede OLMAMALI hem de yeni numaralara girmemeli."""
        d = os.path.join(h, "kararlar")
        nolar = set()
        for f in (os.listdir(d) if os.path.isdir(d) else []):
            m0 = ADR_AD.match(f)
            if m0:
                nolar.add(int(m0.group(1)))
        if yok_sart and _H11_YOK in nolar:
            raise MutantKurulamadi("projede %04d numarali karar ZATEN VAR" % _H11_YOK)
        bas = max(nolar, default=0) + 1
        yeni = list(range(bas, bas + adet))
        if yeni[-1] > _H11_YOK - int(yok_sart):
            raise MutantKurulamadi("yeni karar numarasi %04d siniri asiyor" % (_H11_YOK - int(yok_sart)))
        os.makedirs(d, exist_ok=True)
        return d, yeni

    def _h11_karar(d, no, ek, durum="onerildi", yerini="-", yerine="-"):
        """Yeni karar dosyasi; `konu` hicbir canli bloga denk gelmez (H12 yan bulgusu
        dogmasin), govde kisa (yalniz 'kabul' durumunda olculur)."""
        ad = "%04d-isir-%s.md" % (no, ek)
        yaz(os.path.join(d, ad),
            "---\nno: %04d\nbaslik: isir %s\ndurum: %s\ntarih: %s\nkonu: isir-mutant\n"
            "yerini-aldigi: %s\nyerine-gecen: %s\n---\n\ngovde\n"
            % (no, ek, durum, bugun(), yerini, yerine))
        return ad

    def m_h11t(h):
        """M-H11t — eksen 'numara TEKRARI': ayni yeni numarayla IKI karar dosyasi."""
        d, (a,) = _h11_yeni(h, 1)
        _h11_karar(d, a, "m-h11t-bir")
        _h11_karar(d, a, "m-h11t-iki")

    def m_h11v(h):
        """M-H11v — eksen 'kabul ama govde bos': durum kabul, govde 200 karakterden kisa."""
        d, (a,) = _h11_yeni(h, 1)
        _h11_karar(d, a, "m-h11v", durum="kabul")

    def m_h11ys(h):
        """M-H11ys — eksen 'yerine-gecen sayi degil'. Durum yerine-gecildi: 'dolu ama
        durum' ekseni BASILMASIN."""
        d, (a,) = _h11_yeni(h, 1)
        _h11_karar(d, a, "m-h11ys", durum="yerine-gecildi", yerine="isir-sayi-degil")

    def m_h11yy(h):
        """M-H11yy — eksen 'yerine-gecen yok': hedef SABIT 9999 (projede yok)."""
        d, (a,) = _h11_yeni(h, 1, yok_sart=True)
        _h11_karar(d, a, "m-h11yy", durum="yerine-gecildi", yerine="%04d" % _H11_YOK)

    def m_h11tk(h):
        """M-H11tk — eksen 'TEK YONLU': a -> b yerine-gecme, b geri BAGLAMAZ."""
        d, (a, b) = _h11_yeni(h, 2)
        _h11_karar(d, a, "m-h11tk-eski", durum="yerine-gecildi", yerine="%04d" % b)
        _h11_karar(d, b, "m-h11tk-yeni")

    def m_h11yd(h):
        """M-H11yd — eksen 'dolu ama durum': cift yonlu DOGRU baglanti, ama eski
        kararin durumu 'yerine-gecildi' DEGIL."""
        d, (a, b) = _h11_yeni(h, 2)
        _h11_karar(d, a, "m-h11yd-eski", yerine="%04d" % b)
        _h11_karar(d, b, "m-h11yd-yeni", yerini="%04d" % a)

    def m_h11as(h):
        """M-H11as — eksen 'yerini-aldigi sayi degil'."""
        d, (a,) = _h11_yeni(h, 1)
        _h11_karar(d, a, "m-h11as", yerini="isir-sayi-degil")

    def m_h11ay(h):
        """M-H11ay — eksen 'yerini-aldigi yok': hedef SABIT 9999 (projede yok)."""
        d, (a,) = _h11_yeni(h, 1, yok_sart=True)
        _h11_karar(d, a, "m-h11ay", yerini="%04d" % _H11_YOK)

    def m_h11lo(h):
        """M-H11lo — eksen 'olmayan karara link': canli 9999'a link verir. Temiz bir
        karar da eklenir: kararsiz projede H11 canli linke HIC bakmaz (yoksa sahte
        KACTI). Satir ters tirnak / markdown link DEGIL -> olu baglanti adayi olmaz."""
        d, (a,) = _h11_yeni(h, 1, yok_sart=True)
        _h11_karar(d, a, "m-h11lo")
        _canli_sonuna_yaz(h, "- isir M-H11lo: kararlar/%04d-isir-yok.md" % _H11_YOK)

    def m_h11ly(h):
        """M-H11ly — eksen 'yerine gecilmis karara link': cift yonlu DOGRU yerine-gecme,
        canli ESKI karara link verir."""
        d, (a, b) = _h11_yeni(h, 2)
        eski = _h11_karar(d, a, "m-h11ly-eski", durum="yerine-gecildi", yerine="%04d" % b)
        _h11_karar(d, b, "m-h11ly-yeni", yerini="%04d" % a)
        _canli_sonuna_yaz(h, "- isir M-H11ly: kararlar/" + eski)

    # ---- ISIR: H6/H8/H16 EKSEN MUTANTLARI (besli-paket/IS_EMRI_H8_H6_H16_ISIR.md,
    # 29 Eyl 2026, Onur kilidi "sıradakine geç" — SIK B kalibi AYNEN: tam etiket +
    # eksen parcasi, yeni tasarim YOK). Kapi govdelerine (_kapi_govde H6 erken
    # cikisi, _kapi_h6, _kapi_h8, _kapi_h16) DOKUNULMADI; hepsi ADDITIVE.

    def _h8_koru(h, ad, gerekce):
        """ISIR H8 eksen mutantlari: `ad` dosyasini KORU:BAS/SON isaretleriyle
        olusturur ve `korunan` komutuyla beyan eder (M-H8/M-H8b ile AYNI cagri
        kalibi). Basarisizsa MutantKurulamadi (test kurulum hatasi, kapi
        hukmu degil)."""
        p = os.path.join(h, ad)
        yaz(p, "<!--KORU:BAS-->\nkorunan protokol satiri\n<!--KORU:SON-->\n")
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__), "korunan",
                            "--kok=" + h, "--dosya=" + ad, "--bas=<!--KORU:BAS-->",
                            "--son=<!--KORU:SON-->", "--gerekce=" + gerekce],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if r.returncode != 0:
            raise MutantKurulamadi(r.stderr.strip()[:120])
        return p

    def m_h6y(h):
        """M-H6y — eksen 'HAFIZA DIZINI YOK' (call #2, `_kapi_govde` erken
        cikisi): y.h'nin KENDISI silinir. Erken donus nedeniyle bu kosumda
        BASKA HICBIR kapi (H16 dahil) calismaz — kor kapi kanitiyla tutarli
        TEK eksendir (EK-1: 'biri yeter')."""
        hd = _hdir(h)
        if not os.path.isdir(hd):
            raise MutantKurulamadi("HAFIZA DIZINI zaten yok/dizin degil")
        shutil.rmtree(hd)

    def m_h6b(h):
        """M-H6b — eksen 'ARSIV DIZINI bolumu yok' (call #22): basligin
        KENDISI (ve govdesi) canliden silinir; H6 dizin listesini HICBIR
        YERDE bulamaz."""
        L = satirlar(_canli(h))
        i, j = _bolum_araligi(L, "## ARSIV DIZINI")
        if i is None:
            raise MutantKurulamadi("ARSIV DIZINI bolumu zaten yok")
        yaz(_canli(h), "\n".join(L[:i] + L[j:]))

    def m_h6t(h):
        """M-H6t — eksen 'DIZINDE var ama diskte YOK' (call #24): ARSIV DIZINI
        blogunda GERCEKTE diskte olmayan bir HAFIZA_*.md adi listelenir
        (M-H1o ile AYNI V2SON-ONCESI ekleme teknigi)."""
        L = satirlar(_canli(h))
        son = [j for j, s in enumerate(L) if s.strip() == V2SON]
        if not son:
            raise MutantKurulamadi("V2 arsiv dizini blogu yok (once derle/bolum-kur gerekir)")
        ad = "HAFIZA_ZZ_ISIR_HAYALET.md"
        if os.path.isfile(os.path.join(_hdir(h), ad)):
            raise MutantKurulamadi("hedef ad diskte zaten var")
        L.insert(son[0], "- `%s`" % ad)
        yaz(_canli(h), "\n".join(L))

    def m_h8y(h):
        """M-H8y — eksen 'KORUNAN dosya yok' (call #26): beyandan SONRA
        dosyanin KENDISI silinir."""
        p = _h8_koru(h, "ISIR_H8Y_DOSYA.md", "isir H8y dosya-yok sinamasi")
        os.remove(p)

    def m_h8o(h):
        """M-H8o — eksen 'KORUNAN dosya OKUNAMADI' (call #27): beyandan
        SONRA gecersiz UTF-8 baytlarla degistirilir (M-H1o ile ayni teknik)."""
        p = _h8_koru(h, "ISIR_H8O_DOSYA.md", "isir H8o okunamaz sinamasi")
        with open(p, "wb") as f:
            f.write(b"\xff\xfe isir M-H8o bozuk dosya \xfa\n")

    def m_h8m(h):
        """M-H8m — eksen 'KORUNAN blok bulunamadi' (call #29): beyandan SONRA
        isaretlerin SIRASI TERS cevrilir. Ikisi de TAM 1 kez gecmeye devam
        eder (isaret-cifti sayimi 1/1 kalir) ama bas..son sirasi bozulur —
        `korunan_blok_bul` regex'i sirayla arar, bulamaz."""
        p = _h8_koru(h, "ISIR_H8M_DOSYA.md", "isir H8m blok-bulunamadi sinamasi")
        yaz(p, "<!--KORU:SON-->\nkorunan protokol satiri\n<!--KORU:BAS-->\n")

    def m_h8g(h):
        """M-H8g — eksen 'KORUNAN blok KAPSAMI GENISLEDI' (call #30, B4-6
        gecis): dosyanin GUNCEL icerigi 'son' isaretinin SATIR KUYRUGUNU
        tasir; `_KORUNAN.json` beyanini ELLE (cmd_korunan'i ATLAYARAK) v2.4.1
        (eski, kuyruksuz) kapsamin SHA'siyla yazariz — bugunku GENIS kapsam
        farkli sha verir, ESKI dar kapsam hala tutar -> GECIS hukmu (bkz.
        `korunan_blok_bul_eski`)."""
        bas, son = "<!--KORU:BAS-->", "<!--KORU:SON-->"
        ad = "ISIR_H8G_DOSYA.md"
        p = os.path.join(h, ad)
        icerik = "on metin\n%s\nkorunan govde\n%s ekstra kuyruk\n" % (bas, son)
        yaz(p, icerik)
        m_eski = korunan_blok_bul_eski(icerik, bas, son)
        if m_eski is None:
            raise MutantKurulamadi("eski kapsam eslesmedi (kurulum hatasi)")
        hd = _hdir(h)
        os.makedirs(hd, exist_ok=True)
        yaz(os.path.join(hd, "_KORUNAN.json"),
            json.dumps({"bloklar": [{"dosya": ad, "bas": bas, "son": son,
                                     "sha": sha(m_eski.group(0)),
                                     "gerekce": "isir H8g gecis sinamasi", "tarih": bugun()}]},
                       ensure_ascii=False, indent=1) + "\n")

    def m_h16y(h):
        """M-H16y — eksen 'gunluk YOK' (call #64): KAPSAM KILITLI dort
        dizinden biri tamamen silinir (EK-1: 'h' dali erisilemez —
        kararlar/gunluk/gunluk_ars kullan)."""
        d = os.path.join(h, "gunluk")
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d)
        elif os.path.lexists(d):
            os.remove(d)
        else:
            raise MutantKurulamadi("gunluk zaten yok (kurulum hatasi)")

    def m_h16d(h):
        """M-H16d — eksen 'kararlar DIZIN DEGIL' (call #65): kararlar/
        silinip yerine AYNI ADLA duz bir dosya konur."""
        d = os.path.join(h, "kararlar")
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d)
        elif os.path.lexists(d):
            os.remove(d)
        else:
            raise MutantKurulamadi("kararlar zaten yok (kurulum hatasi)")
        yaz(d, "isir M-H16d: kararlar artik bir dosya\n")

    def m_h16k(h):
        """M-H16k — eksen 'gunluk_ars PROJE DISINA BAGLI' (call #66, EK-1 —
        besli-paket/IS_EMRI_H8_H6_H16_ISIR.md): gunluk_ars (y.h/gunluk —
        'h' dalinin KENDISI DEGIL; EK-1 notu 'h dali erisilemez, H6 erken
        doner') PROJE DISINDAKI bir hedefe baglanir. Once os.symlink;
        yetkisiz Windows'ta OSError (WinError 1314) -> `mklink /J` junction'a
        duser (isdir True, islink False, ama `kok_disina_mi` realpath'le YINE
        yakalar). Ikisi de kurulamazsa MutantKurulamadi: durustce SINANMADI,
        asla sahte KAPI KOR.
        GUVENLIK: baglanti hedefi mutant'in KENDI izole tmp KARDESI —
        `mutant()`in kendi `tmp`si altinda, oradaki `finally: rmtree(tmp)` ile
        TEMIZLENIR — asla gercek kullanici/proje dosyasina isaret ETMEZ."""
        hd = _hdir(h)
        d = os.path.join(hd, "gunluk")
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d)
        elif os.path.lexists(d):
            os.remove(d)
        dis = os.path.join(os.path.dirname(h), "isir_h16k_dis")
        os.makedirs(dis, exist_ok=True)
        try:
            os.symlink(dis, d, target_is_directory=True)
            yontem = "symlink"
        except OSError:
            if os.name != "nt":
                raise MutantKurulamadi("symlink kurulamadi (Windows disinda junction yok)")
            r = subprocess.run(["cmd", "/c", "mklink", "/J", d, dis],
                               capture_output=True, text=True)
            if r.returncode != 0 or not os.path.isdir(d):
                raise MutantKurulamadi("ne symlink ne junction kurulabildi (yetkisiz ortam): "
                                        + (r.stderr or r.stdout or "").strip()[:120])
            yontem = "junction"
        print("  [M-H16k] baglanti yontemi: %s" % yontem)

    # ---- ISIR: TEK TANIK MUTANTLARI (besli-paket/IS_EMRI_TEK_TANIK_ISIR.md, 29 Eyl
    # 2026, Onur kilidi "6 tek tanik"; kanit: OLCUM_RAPORU_29EYL_KALAN18_ERISIM.md).
    # Olculdu: bu alti fail() sabote edilince kapi YESIL basiyordu (kusuru gorebilen
    # BASKA hicbir kapi/etiket yok). Hepsi SIK B kalibi: tam etiket + `icerik_parcasi`.
    # Tarih/konu/dosya adi SABIT yazilmaz — kullanici projesinde "genel-durum"
    # olmayabilir; canlidan TURETILIR, on-kosul yoksa MutantKurulamadi (sahte ISIRDI/
    # KOR yok). Kapi govdelerine DOKUNULMADI.

    def m_hcy(h):
        """M-Hcy — eksen 'CANLI HAFIZA YOK' (`_kapi_govde` erken cikisi): canli
        hafiza dosyasi silinir. Bu satir olurse hicbir kapi kosmaz ve hukum 'YESIL'
        kalirdi (olculdu)."""
        cp = _canli(h)
        if not os.path.isfile(cp):
            raise MutantKurulamadi("canli hafiza zaten yok")
        os.remove(cp)

    def m_h0k(h):
        """M-H0k — eksen '_KAYNAK.md / _CIPA.json yok' (H0 kanit tabani): snapshot
        (`_KAYNAK.md`) silinir; cipa dosyasi yerinde kalir (tek eksik)."""
        p = os.path.join(_hdir(h), "_KAYNAK.md")
        if not os.path.isfile(p):
            raise MutantKurulamadi("snapshot (_KAYNAK.md) yok")
        os.remove(p)

    def m_h10t(h):
        """M-H10t — eksen 'KONULAR.md'de tanimsiz konu' (H10 sozluk): canliya konusu
        sozlukte OLMAYAN bir blok eklenir (M-H10 ile ayni ekleme kalibi)."""
        kn = os.path.join(h, "KONULAR.md")
        if not os.path.isfile(kn):
            raise MutantKurulamadi("KONULAR.md yok — H10 sozluk kolu bu projede kosmaz")
        konu = "zz-isir-tanimsiz"
        if re.search(r"^\|\s*%s\s*\|" % re.escape(konu), oku(kn), re.M):
            raise MutantKurulamadi("'%s' KONULAR.md'de ZATEN tanimli" % konu)
        blok = ['<!-- blok konu="%s" guncel="%s" kaynak="-" -->' % (konu, bugun()),
                "- isir M-H10t: KONULAR.md'de olmayan konu", "<!-- /blok -->"]
        yaz(_canli(h), "\n".join(satirlar(_canli(h)) + [""] + blok))

    def m_h12c(h):
        """M-H12c — eksen 'CANLI BAYAT' (H12 sapma): canlidaki ILK konulu blogun
        konusuyla, tarihi o blogun `guncel`inden +1 gun olan bir gunluk fragmani
        yazilir. Konu/tarih canlidan TUREtilir (sabit 'genel-durum' YAZILMAZ);
        `slug(konu) != konu` ise kapinin `en_yeni` anahtari tutmaz -> sonraki blok."""
        L = satirlar(_canli(h))
        for s in kod_disi(L):
            m0 = BLOK_BAS.search(s)
            if not m0:
                continue
            oz = oznitelik_coz(m0.group(1))
            konu, guncel = oz.get("konu", ""), oz.get("guncel", "")
            if not konu or slug(konu) != konu:
                continue
            try:
                t = _dt.date.fromisoformat(guncel[:10])
            except ValueError:
                continue
            break
        else:
            raise MutantKurulamadi("canlida (slug'lanmis konulu + ISO `guncel`li) blok yok")
        yeni = (t + _dt.timedelta(days=1)).isoformat()
        gd = os.path.join(h, "gunluk")
        os.makedirs(gd, exist_ok=True)
        yaz(os.path.join(gd, "isir-m-h12c-%s.md" % konu),
            "---\nkonu: %s\ntur: durum\ntarih: %s\noturum: -\n---\n\n"
            "isir M-H12c: canli bloktan (%s) YENI fragman\n" % (konu, yeni, guncel))

    def m_h14e(h):
        """M-H14e — eksen 'hafiza tarihi proje dosyalarindan ILERIDE' (H14): hafiza
        DISI bir dosya olusturulur ve kopyadaki TUM dosyalarin mtime'i
        `hafiza_gecikme_gun`+30 gun (canlinin 'Son guncelleme'sinden) geriye cekilir.
        Neden HEPSI: `mutant()` copytree=copy2 mtime'i korur, gercek projede en yeni
        dosya bugunku olabilir; yalniz yeni dosya eklemek YETMEZ, hafiza-disi aday
        kumesini kapidan ayri hesaplamak da kapiyla AYRISABILIRDI (TEK TANIM)."""
        _gec = rc["hafiza_gecikme_gun"]
        if _gec <= 0:
            raise MutantKurulamadi("hafiza_gecikme_gun=0 — H14 KAPALI (bilincli)")
        m0 = re.search(r"Son g[uü]ncelleme:\s*(.{0,40})", oku(_canli(h)))
        t_son = tarih_coz(m0.group(1)) if m0 else None
        if not t_son:
            raise MutantKurulamadi("canlinin 'Son guncelleme' tarihi cozulemedi")
        if t_son > _dt.date.today():
            raise MutantKurulamadi("'Son guncelleme' GELECEKTE — H14 tarihi cozulmus sayilmaz")
        yeni = os.path.join(h, "isir_h14e_proje.txt")
        yaz(yeni, "hafiza DISI proje dosyasi (isir M-H14e)\n")
        ts = _dt.datetime.combine(t_son - _dt.timedelta(days=_gec + 30),
                                  _dt.time(12, 0)).timestamp()
        for k0, _d0, f0 in os.walk(h):
            for f in f0:
                p0 = os.path.join(k0, f)
                if not os.path.islink(p0):
                    try:
                        os.utime(p0, (ts, ts))
                    except OSError:
                        pass
        if abs(os.path.getmtime(yeni) - ts) > 5:
            raise MutantKurulamadi("mtime geri cekilemedi (utime etkisiz)")

    # ---- ISIR: KALAN 12 KOR NOKTA (besli-paket/IS_EMRI_KALAN12_KOR_NOKTA.md, 3 Eki
    # 2026, Onur kilidi "12 kor noktayi da coz"; kanit: OLCUM_RAPORU_29EYL_KALAN18_ERISIM.md).
    # Olculdu: bu 12 fail() sabote edilince kapi YINE kirmizi kaliyordu — ama kusuru BASKA
    # bir etiket gosteriyordu (cogu [H0] muhur) ya da yalniz etiketsiz yetim detay satirlari
    # kaliyordu; yalniz etiketle eslesen bir mutant bu satirlara KORDUR. Hepsi SIK B kalibi:
    # tam etiket + `icerik_parcasi` (fail() metninden KOPYA). Konu/tur/dosya canlidan ve
    # plandan TUREtilir, on-kosul yoksa MutantKurulamadi (sahte ISIRDI/KOR yok). Kapi
    # govdelerine DOKUNULMADI; `cmd_isir` govdesine dal da eklenmedi (CC capasi 30).

    def m_h1kv(h):
        """M-H1kv — eksen '_KOVA.json YOK' (H1-KOVA yerlesim): kova defteri silinir."""
        p = os.path.join(_hdir(h), "_KOVA.json")
        if not os.path.isfile(p):
            raise MutantKurulamadi("_KOVA.json zaten yok")
        os.remove(p)

    def m_h1ks(h):
        """M-H1ks — eksen 'sahte beyan' (H1-KOVA tasima beyani): `_TASINMA.jsonl`'ye
        hedefi OLMAYAN (diskte hicbir dosyaya denk gelmeyen) bir tasima kaydi eklenir.
        Defter satir sonuyla BITMIYORSA (elle duzeltilmis saglikli proje) kayit once yeni
        satir alir: yoksa son satira YAPISIR, defter bozulur ve kapi [H1-KOVA]'ya hic
        ulasmaz (bagimsiz turda SAHTE KACTI uretti, olculdu)."""
        yol = os.path.join(_hdir(h), "_TASINMA.jsonl")
        hedef_ad = "HAFIZA_99_isir_h1ks_yok.md"
        if os.path.exists(os.path.join(_hdir(h), hedef_ad)):
            raise MutantKurulamadi("%s diskte ZATEN var — 'hedefi olmayan' kayit kurulamaz" % hedef_ad)
        ham = open(yol, "rb").read() if os.path.isfile(yol) else b""
        kayit = {"t": _dt.datetime.now().isoformat(timespec="seconds"),
                 "hedef": hedef_ad, "not": "isir M-H1ks: sahte tasima beyani",
                 "satirlar": ["isir M-H1ks: hedefte OLMAYAN sahte tasima satiri"]}
        with open(yol, "ab") as f:
            if ham and not ham.endswith(b"\n"):
                f.write(b"\n")
            f.write(json.dumps(kayit, ensure_ascii=False).encode("utf-8") + b"\n")

    def m_h4k(h):
        """M-H4k — eksen '... +N OLU BAGLANTI daha' (H4 ekran kirpmasi): kapi ilk 10 olu
        yolu ayri basar, KALANI tek satirda sayar; bu satira ulasmak icin en az 11 olu
        backtick yolu gerekir (12 yazilir). Adlar benzersizdir: 'tasinmis' sayilmazlar."""
        yollar = ["- bkz `belgeler/ZZ_isir_h4k_%02d_asla_yok_9f3a.md`" % i for i in range(12)]
        with open(_canli(h), "a", encoding="utf-8", newline="\n") as f:
            f.write("\n" + "\n".join(yollar) + "\n")

    def m_h5r(h):
        """M-H5r — eksen 'kanonik_artefakt GECERSIZ regex' (H5): politika dosyasinda
        derlenemeyen bir desen (`(ab`) yazilir."""
        rp = os.path.join(h, RC_AD)
        c = json.loads(oku(rp)); c["kanonik_artefakt"] = "(ab"
        yaz(rp, json.dumps(c, ensure_ascii=False, indent=2) + "\n")

    def m_h10g(h):
        """M-H10g — eksen 'GIRINTILI blok isareti' (H10): canli sonuna SUTUN 0'da OLMAYAN bir
        blok isareti eklenir (hicbir blok sayilmaz, yalniz girintili-isaret olcumu yanar)."""
        with open(_canli(h), "a", encoding="utf-8", newline="\n") as f:
            f.write('\n  <!-- blok konu="isir-h10g" guncel="%s" kaynak="-" -->\n' % bugun())

    def m_h12s(h):
        """M-H12s — eksen "'Son guncelleme: ...' satiri yok" (H12 tazelik): canlidan
        `Son guncelleme:` iceren TUM satirlar silinir (kapinin regex'i dosyanin her yerine bakar)."""
        cp = _canli(h)
        L = satirlar(cp)
        yeni = [s for s in L if not re.search(r"Son g[uü]ncelleme:", s)]
        if len(yeni) == len(L):
            raise MutantKurulamadi("canlida 'Son guncelleme:' satiri yok")
        yaz(cp, "\n".join(yeni))

    def _plan_serileri(pt):
        """SAKLAMA_PLANI.md'deki seri satirlari [(satir_indeksi, ilk_hucre)] — `_kapi_h13`'un
        seri regex'inin KOPYASI (kapi govdesine dokunulmaz). Ayrisirlarsa mutant KACTI/
        KURULAMADI gorunur, sessiz yesil olmaz."""
        out = []
        for i, s in enumerate(pt.split("\n")):
            m0 = re.match(r"^\|\s*([^|]+?)\s*\|", s)
            if m0 and not set(m0.group(1)) <= set("-: ") and m0.group(1).lower() != "seri":
                out.append((i, m0.group(1)))
        return out

    def m_h13s(h):
        """M-H13s — eksen 'anlamli seri yok' (H13 plan): planda 3'ten AZ seri kalir. Ilk iki
        seri satiri durur, digerleri TABLO DISINA prozaya cevrilir: seri ADLARI planda
        GECMEYE devam eder, boylece 'PLANSIZ SERI' (5030) AYNI anda yanmaz."""
        p = os.path.join(h, "SAKLAMA_PLANI.md")
        if not os.path.isfile(p):
            raise MutantKurulamadi("SAKLAMA_PLANI.md yok")
        L = oku(p).split("\n")
        seriler = _plan_serileri("\n".join(L))
        if len(seriler) < 3:
            raise MutantKurulamadi("planda zaten 3'ten az seri (%d)" % len(seriler))
        for i, ad0 in seriler[2:]:
            L[i] = "- isir M-H13s: seri tablodan cikarildi: %s" % ad0
        yaz(p, "\n".join(L))

    def m_h13p(h):
        """M-H13p — eksen 'PLANSIZ SERI' (H13 plan <-> arsiv): `arsiv/<tur>` DOLU, planda o tur
        YOK. Tur `arsiv_turleri`nden PLANDA GECMEYEN ilk ogedir (plana dokunulmaz); hepsi
        planda geciyorsa ilkinin adi plandan degistirilir (seri SAYISI korunur: 'anlamli seri yok'
        (5022) yanmaz). `arsiv_turleri` BOS ise bu eksen projede YOKTUR (kapi dongusu hic donmez):
        MutantUygulanmaz — KURULAMADI degil, cikis kodu degismez (bagimsiz turda olculdu: eski
        hali planda tur gecmeyen SAGLIKLI projede isir exit 0 -> 2 yapiyordu)."""
        turler = rc["arsiv_turleri"]
        if not turler:
            raise MutantUygulanmaz("arsiv_turleri bos — 'PLANSIZ SERI' ekseni bu projede yok")
        p = os.path.join(h, "SAKLAMA_PLANI.md")
        if not os.path.isfile(p):
            raise MutantKurulamadi("SAKLAMA_PLANI.md yok")
        pt = oku(p)
        sinir = lambda t: r"(?<![a-z0-9_])" + re.escape(t.lower()) + r"(?![a-z0-9_])"
        tur = next((t for t in turler if not re.search(sinir(t), pt.lower())), None)
        if tur is None:
            tur = turler[0]
            yeni = re.sub(sinir(tur), "isir-h13p-adi-degisti", pt, flags=re.I)
            if re.search(sinir(tur), yeni.lower()) or len(_plan_serileri(yeni)) < 3:
                raise MutantKurulamadi("tur '%s' plandan temiz cikarilamadi (ya da seri sayisi <3)" % tur)
            yaz(p, yeni)
        d0 = os.path.join(h, "arsiv", tur)
        os.makedirs(d0, exist_ok=True)
        yaz(os.path.join(d0, "isir_m_h13p.md"), "isir M-H13p: dolu arsiv serisi\n")

    def m_h2d(h):
        """M-H2d — eksen 'DEFTERLER SISTI' (H2 defter boyutu): kapi YALNIZ `getsize` toplar (icerik
        okunmaz); gecerli bir JSON defterin SONUNA bosluk eklenir (JSON sondaki bosluga dayanir:
        baska kapi parse hatasiyla gurultu uretmez). 6 MB: kapinin 5 MB esiginin USTU."""
        for ad0 in ("_DUZELTMELER.json", "_KOVA.json", "_KORUNAN.json"):
            p = os.path.join(_hdir(h), ad0)
            if os.path.isfile(p):
                break
        else:
            raise MutantKurulamadi("bosluk eklenebilecek JSON defter yok")
        with open(p, "ab") as f:
            f.write(b" " * (6 * 1024 * 1024))

    def m_h17b(h):
        """M-H17b — eksen '`## GUNCEL DURUM` bolumu YOK' (H17 derleme hedefi): baslik degistirilir.
        Kapi `#` ile baslayan HERHANGI eslesen satiri yeterli sayar (kod citi icindeki ornek ve
        '## GUNCEL DURUM ARSIVI' gibi alt-dizge eslesmeleri dahil): kapinin yukleminin AYNISIYLA
        TUM eslesen satirlar degistirilir; yalniz ilki degistirilince saglikli projede SAHTE
        KACTI uretiyordu (bagimsiz turda olculdu)."""
        L = satirlar(_canli(h))
        idx = [i for i, s in enumerate(L) if s.startswith("#") and bas_eslesir(s, "## GUNCEL DURUM")]
        if not idx:
            raise MutantKurulamadi("## GUNCEL DURUM bolumu yok")
        for i in idx:
            L[i] = "## ISIR M-H17b BASLIK DEGISTI"
        yaz(_canli(h), "\n".join(L))

    def m_hlink(h):
        """M-HLINK — eksen 'proje DISINDA da bir adi var' (H-LINK, `yol_on_kontrol` cok-adli kolu):
        canli hafizanin PROJE DISINDA ve AYNI birimde bir hardlink'i kurulur. Dis dizin mutantin
        KENDI tmp kokunde, proje alt dizininin YANINDA (`rmtree(tmp)` hepsini siler). Hardlink
        kurulamazsa (dosya sistemi/OS izin vermiyor) bu TEST HATASI degil, olcum ekseninin bu
        ortamda OLMAMASIDIR: MutantUygulanmaz + sebep (sessiz atlama YOK)."""
        hedef = _canli(h)
        dis = os.path.join(os.path.dirname(os.path.abspath(h)), "dis_hlink")
        os.makedirs(dis, exist_ok=True)
        try:
            os.link(hedef, os.path.join(dis, "yedek_" + os.path.basename(hedef)))
        except (OSError, NotImplementedError, AttributeError) as e:
            raise MutantUygulanmaz("hardlink kurulamadi (%s: %s)" % (type(e).__name__, e)) from e
        if os.stat(hedef).st_nlink < 2:
            raise MutantUygulanmaz("hardlink kuruldu ama st_nlink 2'den kucuk (dosya sistemi bildirmiyor)")

    # `mutant()` cercevesi, YALNIZ `MutantUygulanmaz`i da yakalayan AYRI kosucu: ekseni projede/
    # ortamda OLMAYABILEN mutantlar (M-HLINK: dosya sistemi hardlink vermeyebilir; M-H13p:
    # `arsiv_turleri` bos olabilir). `sinamalar` dongusu MutantUygulanmaz'i yakalamaz ve
    # `cmd_isir` govdesine `except` eklemek CC capasini (30) oynatir; bu yuzden hepsi bu ic
    # fonksiyondadir ve govdeden DUZ cagrilir. Girdiler `sinamalar_git` ile AYNI 4'lu bicimdedir
    # (ad, kapi, fn, parca) — faz0/isir_eslesme_mutanti.py ikisini de okur. NOT: `uygulanmaz.append`
    # ifadesi `isir_uygulanmaz_mutanti` KOL 4'un capasindan (git dongusundeki satir) FARKLI
    # yazilir; ayni satir 2 kez gecerse KOL 4 OLCULEMEDI olur.
    sinamalar_ortam = [
        ("M-HLINK hardlink proje DISINDA", "H-LINK", m_hlink, "proje DISINDA"),
        ("M-H13p arsiv dolu, planda tur yok", "H13", m_h13p, "PLANSIZ SERI"),
    ]

    def _ortam_kos():
        for ad, kapi, fn, parca in sinamalar_ortam:
            try:
                ok, k, c = mutant(ad, kapi, fn, parca)
            except MutantUygulanmaz as e:
                uygulanmaz.append((ad, kapi, e.args[0]))
                print("  %-42s -> UYGULANMAZ (%s)" % (ad, e.args[0]))
                continue
            except MutantKurulamadi as e:
                kurulamayan.append((ad, kapi, str(e)))
                print("  %-42s -> KURULAMADI (test hatasi, kapi hukmu degil)" % ad)
                continue
            except Exception as e:
                kurulamayan.append((ad, kapi, "beklenmeyen: %r" % (e,)))
                print("  %-42s -> KURULAMADI (beklenmeyen: %s)" % (ad, type(e).__name__))
                continue
            print("  %-42s -> %s" % (ad, "ISIRDI ✓" if ok else "KACTI ✗"))
            if not ok:
                kacan.append((ad, kapi, c[:400]))

    # KALEM 2 (SIK B) + H11 turu: eksen parcasi isteyen mutantlarin TEK tablosu (kapi
    # fark etmez). Mutant etiketle YETINMEZ, kendi EKSEN cumlesinden bir parca da ister.
    # Parcalar fail() cumlelerinden alindi (var olmayan hedefte sabit 9999 dahil); her
    # biri motordaki fail() SABLONLARINDAN TAM BIRINE uyar. Oz sinama
    # faz0/isir_eslesme_mutanti.py'dedir ve bu sozlugu AST ile okur: tablo TEK yerde
    # durur, anahtarlar asagidaki `sinamalar` adlaridir.
    _eksen_parca = {
        "M-H1  butunluk (canli satir silindi)": "satir KAYIP (snapshot'ta var, hicbir ciktida yok)",
        "M-H1b baseline-SONRASI blok silindi": "satir KAYIP (snapshot'ta var, hicbir ciktida yok)",
        "M-H1d sahte duzeltme beyani": "beyan edilen DUZELTME kaynagi snapshot'ta YOK",
        "M-H1g gerekcesiz duzeltme": "GEREKCESIZ",
        "M-H1y YENI beyani snapshot'ta zaten var": "ZATEN VAR (kayip maskeleme suphesi)",
        "M-H1o okunamayan arsiv dosyasi": "arsiv dosyasi OKUNAMADI",
        "M-H1s beyansiz ekleme (--siki)": "satir BEYANSIZ EKLENMIS (--siki)",
        "M-H11 karar butunlugu (numara boslugu)": "ADR numara BOSLUGU",
        "M-H11t numara TEKRARI (ayni no iki dosya)": "ADR numarasi TEKRAR ediyor",
        "M-H11v kabul ama govde bos": "durum 'kabul' ama govde neredeyse bos",
        "M-H11ys yerine-gecen SAYI DEGIL": "yerine-gecen SAYI DEGIL",
        "M-H11yy yerine-gecen 9999 yok": "yerine-gecen 9999 yok",
        "M-H11tk yerine-gecme TEK YONLU": "yerine-gecme baglantisi TEK YONLU",
        "M-H11yd yerine-gecen dolu, durum yanlis": "yerine-gecen dolu ama durum",
        "M-H11as yerini-aldigi SAYI DEGIL": "yerini-aldigi SAYI DEGIL",
        "M-H11ay yerini-aldigi 9999 yok": "yerini-aldigi 9999 yok",
        "M-H11lo canli link: olmayan karar": "canli hafiza olmayan bir karara link veriyor",
        "M-H11ly canli link: yerine gecilmis karar": "canli hafiza YERINE GECILMIS karara link veriyor",
        "M-H6  dizin (dizinsiz arsiv dosyasi)": "arsiv dosyasi DIZINDE YOK",
        "M-H6y HAFIZA DIZINI yok (govde erken cikis)": "HAFIZA DIZINI YOK",
        "M-H6b ARSIV DIZINI bolumu yok": "ARSIV DIZINI bolumu yok",
        "M-H6t DIZINDE var, diskte yok": "DIZINDE var ama diskte YOK",
        "M-H8  korunan blok (beyansiz degisim)": "KORUNAN blok DEGISMIS (beyansiz)",
        "M-H8b  korunan blok: SAHTE KOPYA ile gizleme": "KORUNAN isaret cifti",
        "M-H8y KORUNAN dosya yok": "KORUNAN dosya yok",
        "M-H8o KORUNAN dosya okunamadi": "KORUNAN dosya OKUNAMADI",
        "M-H8m KORUNAN blok bulunamadi": "KORUNAN blok bulunamadi",
        "M-H8g KORUNAN blok kapsami genisledi": "KORUNAN blok KAPSAMI GENISLEDI",
        "M-H16y gunluk yok": "gunluk YOK",
        "M-H16d kararlar dizin degil": "kararlar DIZIN DEGIL",
        "M-H16k gunluk_ars proje disina bagli": "gunluk_ars PROJE DISINA BAGLI",
        "M-Hcy canli hafiza YOK (dosya silindi)": "CANLI HAFIZA YOK",
        "M-H0k snapshot (_KAYNAK.md) silindi": "_KAYNAK.md / _CIPA.json yok",
        "M-H10t KONULAR.md'de tanimsiz konu": "tanimsiz konu",
        "M-H12c canli bloktan YENI fragman": "CANLI BAYAT",
        "M-H14e hafiza proje dosyalarindan ILERIDE": "gun ILERIDE",
        "M-H0x CIPA BOZULDU (snapshot SHA)": "CIPA BOZULDU",
        "M-H1kv _KOVA.json silindi": "_KOVA.json YOK",
        "M-H1ks sahte tasima beyani": "sahte beyan",
        "M-H4k 11+ olu baglanti (kirpma)": "OLU BAGLANTI daha",
        "M-H5r gecersiz kanonik_artefakt regex": "GECERSIZ regex",
        "M-H10g girintili blok isareti": "GIRINTILI blok",
        "M-H12s 'Son guncelleme' satiri silindi": "'Son guncelleme: ...' satiri yok",
        "M-H13s planda 3'ten az anlamli seri": "anlamli seri yok",
        "M-H2d defterler tavan ustu (bosluk)": "DEFTERLER SISTI",
        "M-H17b GUNCEL DURUM basligi degisti": "`## GUNCEL DURUM` bolumu YOK",
    }
    # H16'nin uc fail() cagrisi DORT dizin (kararlar/gunluk/gunluk_ars/h) icin
    # AYNI sablonu ("%s YOK: %s" vb.) TEK cagri yerinden basar — dizin adi
    # (`ad`) kaynakta bir DEGISKENDIR, literal DEGIL. Yukaridaki parcalar bu
    # yuzden RUNTIME ciktiya (yukarida, `mutant()`in `icerik_parcasi in c`
    # kontrolu) gore secildi; isir_eslesme_mutanti.py bunlari STATIK sablonla
    # degil, H11'deki gibi POZISYONLA (fonksiyon + sira) dogrular (bkz. o
    # betikteki H16_HEDEF/H6_HEDEF/H8_HEDEF).
    # KALEM 3: `--siki` YALNIZ eksen-6 mutantina verilir; digerleri varsayilanla kosar.
    _h1_secenek = {"M-H1s beyansiz ekleme (--siki)": dict(siki=True)}

    sinamalar = [
        ("M-H0  cipa (snapshot kurcalandi)", "H0", m_h0),
        ("M-H1  butunluk (canli satir silindi)", "H1", m_h1),
        ("M-H1K kova (beyansiz canli->arsiv)", "H1-KOVA", m_kova),
        ("M-H2  sisme (tavan asildi)", "H2", m_h2),
        ("M-H3  bolum (zorunlu baslik silindi)", "H3", m_h3),
        ("M-H4  olu baglanti (yok dosya)", "H4", m_h4),
        ("M-H5  surum tekilligi (2 kanonik artefakt)", "H5", m_h5),
        ("M-H6  dizin (dizinsiz arsiv dosyasi)", "H6", m_h6),
        ("M-H7  kural evi (kural yanlis bolumde)", "H7", m_h7),
        ("M-H8  korunan blok (beyansiz degisim)", "H8", m_h8),
        ("M-H10 konu tekilligi (ayni konu 2 blok)", "H10", m_h10),
        ("M-H11 karar butunlugu (numara boslugu)", "H11", m_h11),
        ("M-H12 bayatlik (tarih 2000)", "H12", m_h12),
        ("M-H13 saklama plani (silindi)", "H13", m_h13),
        ("M-H14 disiplin (proje ilerledi, hafiza durdu)", "H14", m_h14),
        ("M-H1b baseline-SONRASI blok silindi", "H1", m_h1b),
        ("M-H0b zincir gerekcesi tahrif edildi", "H0", m_h0b),
        ("M-H10b kapanmamis blok", "H10", m_h10b),
        ("M-H12b GELECEK tarih", "H12", m_h12b),
        ("M-H4b Turkce adli olu baglanti", "H4", m_h4b),
        ("M-H15a politika: kural isaretleri bosaltildi", "H15", m_h15a),
        ("M-H15b politika: tavan_kb sisirildi", "H15", m_h15b),
        ("M-H15c politika: KONULAR.md silindi", "H15", m_h15c),
        ("M-H0c  politika dosyasi muhursuz degisti", "H0", m_h0c),
        ("M-H7b  'ASLA' kurali yanlis evde", "H7", m_h7b),
        ("M-H10c kapanmamis kod citi (bloklari yutar)", "H10", m_h10c),
        ("M-H10d DENGELI cit gercek blogu gizliyor", "H10", m_h10d),
        ("M-H14b git kolu: TURKCE adli commitsiz degisiklik", "H14", m_h14b),
        ("M-H8b  korunan blok: SAHTE KOPYA ile gizleme", "H8", m_h8b),
        ("M-H0d  zincir 0 BAYTA indirildi (tahrif maskeleme)", "H0", m_h0d),
        ("M-H0t  halka zamani GELECEGE alindi (hash yenilendi)", "H0", m_h0t),
        ("M-H1d sahte duzeltme beyani", "H1", m_h1d),
        ("M-H1g gerekcesiz duzeltme", "H1", m_h1g),
        ("M-H1y YENI beyani snapshot'ta zaten var", "H1", m_h1y),
        ("M-H1o okunamayan arsiv dosyasi", "H1", m_h1o),
        ("M-H1s beyansiz ekleme (--siki)", "H1", m_h1s),
        ("M-H11t numara TEKRARI (ayni no iki dosya)", "H11", m_h11t),
        ("M-H11v kabul ama govde bos", "H11", m_h11v),
        ("M-H11ys yerine-gecen SAYI DEGIL", "H11", m_h11ys),
        ("M-H11yy yerine-gecen 9999 yok", "H11", m_h11yy),
        ("M-H11tk yerine-gecme TEK YONLU", "H11", m_h11tk),
        ("M-H11yd yerine-gecen dolu, durum yanlis", "H11", m_h11yd),
        ("M-H11as yerini-aldigi SAYI DEGIL", "H11", m_h11as),
        ("M-H11ay yerini-aldigi 9999 yok", "H11", m_h11ay),
        ("M-H11lo canli link: olmayan karar", "H11", m_h11lo),
        ("M-H11ly canli link: yerine gecilmis karar", "H11", m_h11ly),
        ("M-H6y HAFIZA DIZINI yok (govde erken cikis)", "H6", m_h6y),
        ("M-H6b ARSIV DIZINI bolumu yok", "H6", m_h6b),
        ("M-H6t DIZINDE var, diskte yok", "H6", m_h6t),
        ("M-H8y KORUNAN dosya yok", "H8", m_h8y),
        ("M-H8o KORUNAN dosya okunamadi", "H8", m_h8o),
        ("M-H8m KORUNAN blok bulunamadi", "H8", m_h8m),
        ("M-H8g KORUNAN blok kapsami genisledi", "H8", m_h8g),
        ("M-H16y gunluk yok", "H16", m_h16y),
        ("M-H16d kararlar dizin degil", "H16", m_h16d),
        ("M-H16k gunluk_ars proje disina bagli", "H16", m_h16k),
        ("M-Hcy canli hafiza YOK (dosya silindi)", "H-", m_hcy),
        ("M-H0k snapshot (_KAYNAK.md) silindi", "H0", m_h0k),
        ("M-H10t KONULAR.md'de tanimsiz konu", "H10", m_h10t),
        ("M-H12c canli bloktan YENI fragman", "H12", m_h12c),
        ("M-H14e hafiza proje dosyalarindan ILERIDE", "H14", m_h14e),
        # KALAN 12 KOR NOKTA (11 burada + M-HLINK `sinamalar_baglanti`da). M-H0x, M-H0 ile AYNI
        # tetigi (snapshot'a bayt ekle) kullanir ama `[H0]` etiketiyle YETINMEZ: 3911 sabote
        # edilince kusur "MUHURSUZ" ile AYNI etiketten yanmaya devam eder, yalniz parca ayirir.
        ("M-H0x CIPA BOZULDU (snapshot SHA)", "H0", m_h0),
        ("M-H1kv _KOVA.json silindi", "H1-KOVA", m_h1kv),
        ("M-H1ks sahte tasima beyani", "H1-KOVA", m_h1ks),
        ("M-H4k 11+ olu baglanti (kirpma)", "H4", m_h4k),
        ("M-H5r gecersiz kanonik_artefakt regex", "H5", m_h5r),
        ("M-H10g girintili blok isareti", "H10", m_h10g),
        ("M-H12s 'Son guncelleme' satiri silindi", "H12", m_h12s),
        ("M-H13s planda 3'ten az anlamli seri", "H13", m_h13s),
        ("M-H2d defterler tavan ustu (bosluk)", "H2", m_h2d),
        ("M-H17b GUNCEL DURUM basligi degisti", "H17", m_h17b),
    ]
    print("=== ISIRMA KANITI (kor kapi protokolu) ===")
    print("temiz surum: YESIL ✓ (yanlis-pozitif yok)\n")
    kacan = []
    for ad, kapi, fn in sinamalar:
        try:
            ok, k, c = mutant(ad, kapi, fn, _eksen_parca.get(ad), **_h1_secenek.get(ad, {}))
        except MutantKurulamadi as e:
            # TESTIN kendi hatasi — kapi hukmu DEGIL. Ayri raporlanir (Fable Bulgu 3).
            kurulamayan.append((ad, kapi, str(e)))
            print("  %-42s -> KURULAMADI (test hatasi, kapi hukmu degil)" % ad)
            continue
        except Exception as e:
            kurulamayan.append((ad, kapi, "beklenmeyen: %r" % (e,)))
            print("  %-42s -> KURULAMADI (beklenmeyen: %s)" % (ad, type(e).__name__))
            continue
        print("  %-42s -> %s" % (ad, "ISIRDI ✓" if ok else "KACTI ✗"))
        if not ok:
            kacan.append((ad, kapi, c[:400]))

    _ortam_kos()         # M-HLINK, M-H13p: ISIRDI/KACTI/KURULAMADI/UYGULANMAZ (ic fonksiyon: govdeye dal eklenmez)

    # ---- KOMUT SINAMALARI (kapi mutanti degil; komut davranisi) ----------
    komut_sinamalari = [
        ("M-KACIS CLI yol argumani kok DISINA (emekli/korunan)", "KACIS", k_kacis),
        ("M-KILIT kilit sahipligi (baskasinin kilidi)", "KILIT", k_kilit),
        ("M-AKLAMA silinmis/bos zincirle tahrif aklama", "AKLAMA", k_aklama),
        ("M-DEVIR yeniden capalama gizlenemiyor", "DEVIR", k_devir),
        ("M-KILITK kilit KAPSAMI (kur/devral kilit aliyor mu)", "KILIT", k_kilit_kapsam),
    ]
    for ad, etiket, fn in komut_sinamalari:
        try:
            ok, k, c = komut_sinamasi(ad, fn)
        except MutantKurulamadi as e:
            kurulamayan.append((ad, etiket, str(e)))
            print("  %-42s -> KURULAMADI (test hatasi, komut hukmu degil)" % ad)
            continue
        except Exception as e:
            kurulamayan.append((ad, etiket, "beklenmeyen: %r" % (e,)))
            print("  %-42s -> KURULAMADI (beklenmeyen: %s)" % (ad, type(e).__name__))
            continue
        print("  %-42s -> %s" % (ad, "ISIRDI ✓" if ok else "KACTI ✗"))
        if not ok:
            kacan.append((ad, etiket, c[:400]))

    # ---- GIT'E BAGLI MUTANTLAR (mutant_git; kopyaya .git DAHIL alinir) ----
    # KALEM 1 (IS_EMRI_ISIR_GIT_VE_ORTAM_KAPISI.md, 7 Eyl 2026): yukaridaki
    # `sinamalar`/`komut_sinamalari` cercevelerine DOKUNULMADI. Bu H12'nin ve
    # H14'un git kolunu (t_git > t_son -> 'kayit birakildi, damga donmus') VE
    # (TEK TANIK turu, IS_EMRI_TEK_TANIK_ISIR.md, 29 Eyl 2026) M-H9'u sinar: git
    # izlenirligi (zincir index'ten cikarilip commit'lenir). Eski "M-H9 ->
    # SINANMADI" satiri ve "H9 icin mutant YOK" cumlesi M-H9 kosunca YALAN
    # olurdu; SONUC satirinin kuyrugu artik M-H9'un durumunu soyler. `mutant_git`
    # eslesmesi ETIKET ([H9]) VE parca ister; parca H12'nin "git'te %s tarihinde"
    # sablonuna da statik olarak uyar ama o fail() [H12] etiketlidir (KOL O TEK TANIK
    # tekilligi AYNI etiketli fail()'ler arasinda arar).
    sinamalar_git = [
        ("M-H12g git kolu: damga eski, defter COMMIT'LENDI", "H12", m_h12g, "commit'lenmis"),
        ("M-H14g git kolu: defter commit'lendi, damga DONDU", "H14", m_h14g, "TARIH DAMGASI DONMUS"),
        ("M-H9  git izlenirligi (zincir index'ten cikti)", "H9", m_h9, "git'te IZLENMIYOR"),
    ]
    for ad, kapi, fn, parca in sinamalar_git:
        try:
            ok, k, c = mutant_git(ad, kapi, fn, parca)
        except MutantUygulanmaz as e:
            uygulanmaz.append((ad, kapi, str(e)))
            print("  %-42s -> UYGULANMAZ (projede git yok)" % ad)
            continue
        except MutantKurulamadi as e:
            kurulamayan.append((ad, kapi, str(e)))
            print("  %-42s -> KURULAMADI (test hatasi, kapi hukmu degil)" % ad)
            continue
        except Exception as e:
            kurulamayan.append((ad, kapi, "beklenmeyen: %r" % (e,)))
            print("  %-42s -> KURULAMADI (beklenmeyen: %s)" % (ad, type(e).__name__))
            continue
        print("  %-42s -> %s" % (ad, "ISIRDI ✓" if ok else "KACTI ✗"))
        if not ok:
            kacan.append((ad, kapi, c[:400]))

    if uygulanmaz:
        # KALEM 1 (IS_EMRI_UYGULANMAZ.md): bu KAPI KORLUGU degil, SINANMADI da
        # degil — projede git YOK, olcum ekseni bu projede yok. Cikis kodunu
        # ETKILEMEZ, "kosulan mutant" sayisina GIRMEZ (asagida ayri sayilir).
        print("\nUYGULANMAZ (%d) — olcum ekseni bu projede/ortamda YOK (sebep satirda), kapi korlugu DEGIL:"
              % len(uygulanmaz))
        for ad, kapi, sebep in uygulanmaz:
            print("  %-42s [%s] %s" % (ad, kapi, sebep))
        print("  -> Bu kollar 'kosulan mutant'a GIRMEZ, SINANMADI DEGILDIR, cikis kodunu ETKILEMEZ.")
    if kurulamayan:
        print("\nKURULAMAYAN MUTANT (%d) — bunlar KAPI KORLUGU DEGIL, testin kendi eksigi:" % len(kurulamayan))
        for ad, kapi, sebep in kurulamayan:
            print("  %-42s [%s] %s" % (ad, kapi, sebep))
        print("  -> Bu kapilar bu projede SINANMADI; hukumleri 'OLCULMEDI'dir.")
    if kacan:
        print("\nSONUC: %d KAPI KOR — o kapilarin 'temiz' hukmu GECERSIZDIR." % len(kacan))
        for ad, kapi, c in kacan:
            print("\n--- %s (%s) ---\n%s" % (ad, kapi, c))
        return 1
    kosulan = (len(sinamalar) + len(komut_sinamalari) + len(sinamalar_git) + len(sinamalar_ortam)
               - len(kurulamayan) - len(uygulanmaz))
    if any(a.startswith("M-H9 ") for a, _, _ in uygulanmaz):
        h9_kuyruk = "izlenirlik mutanti (M-H9) UYGULANMAZ — projede git yok."
    elif any(a.startswith("M-H9 ") for a, _, _ in kurulamayan):
        h9_kuyruk = "izlenirlik mutanti (M-H9) KURULAMADI — SINANMADI'ya dahil."
    else:
        h9_kuyruk = "izlenirlik mutanti (M-H9) OLCULDU."
    # KALEM 1 (IS_EMRI_UYGULANMAZ.md, 7 Eyl 2026): SONUC satirinin METNI
    # BIREBIR korunur — `t_y42.py` sat. 1099 (B-7 kolu) tam da bu satirdaki
    # "SINANMADI · H9" alt dizesini ARAR (`skill/scripts/t_y42.py`'ye
    # DOKUNULMAZ). UYGULANMAZ sayisi bu yuzden AYRI bir satirda basilir,
    # SONUC satirinin icine KARISTIRILMAZ (readme_mutanti'nin `_SONUC` regex'i
    # de aynen "ISIRIYOR · N SINANMADI" dizisini ARDISIK bekler).
    if uygulanmaz:
        print("  (%d kol UYGULANMAZ — olcum ekseni yok; yukarida ayrica listelendi, bu sayiya GIRMEZ)"
              % len(uygulanmaz))
    # `t_y42.py` B-7 ve `readme_mutanti` bu cumlenin "ISIRIYOR · N SINANMADI · H9"
    # ONEKINI arar; onek BIREBIR korunur, yalniz kuyruk M-H9'un durumunu soyler.
    print("\nSONUC: %d/%d kosulan mutant ISIRIYOR · %d SINANMADI · H9 %s"
          % (kosulan, kosulan, len(kurulamayan), h9_kuyruk))
    # FABLE 3. TUR · B-7: "kurulamayan mutant" ile "kacan mutant" ayni cikis koduna
    # (1) katlaniyordu. Oysa ikisi TAMAMEN farkli hukumler: kacan mutant KAPI KORLUGU
    # (ciddi), kurulamayan mutant testin kendi on-kosulunun saglanmamasi. Taze bir
    # `kur` projesinde M-H1b kurulamaz (henuz `derle` kosulmamis) — bu SAGLIKLI bir
    # projedir, ama `isir && ...` diyen CI sarmalayicisi onu basarisiz etiketliyordu.
    # Artik: 0 = hepsi isirdi · 1 = KAPI KOR (kacan var) · 2 = olculemeyen mutant var.
    print("  CIKIS KODLARI: 0 hepsi isirdi · 1 KAPI KOR (kacan var) · "
          "2 olculemeyen mutant · 4 temiz surum zaten FAIL")
    if kurulamayan:
        return 2
    return 0

# ------------------------------------------------------------------ skill-kur
# IS_EMRI_SKILL_KUR.md (30 Eyl 2026, Onur kilidi): paketin gidecegi yer. KOPYA + OLC;
# baglanti/symlink kurulumu YOK; var olan FARKLIysa DUR, `--guncelle` ile YEDEKLE (silme
# yok). Bu bir KOMUTTUR, kapi degil: hukum cagrisi (`fail`) KULLANILMAZ.
_SKILL_KUR_AD = "hafiza-kur"
# KALEM 2 (IS_EMRI_TAKMA_AD_BEYAZ_LISTE.md, 1 Eki 2026, Onur kilidi): paketin ve kurulumun ICERIGI BEYAZ LISTEDIR,
# kara liste degil. Sebep (OLCULDU 1 Eki 2026, `deneme_b4e/arsiv/PROJE_HAFIZA.md`): eski kara liste `deneme`yi TAM ad
# eslemesiyle eliyordu, `.gitignore` ise `skill/scripts/deneme*/` onekiyle; fark SIZINTI idi — cop pakete ve kullanicinin
# `~/.claude/skills/` dizinine gitti, ve motorun kendi olcumu ile `paketle.sh` KAPI-2'si AYNI kuraldan turedigi icin ikisi
# de KOR kaldi (paylasilan kural = paylasilan korluk). Artik: `SKILL.md` (kok) · `references/*.md` · `scripts/*.py`
# (tek seviye); BASKA HER DOSYA alinmaz ve `DISARIDA BIRAKILDI:` satiriyla GORUNUR kilinir. `__pycache__` ve nokta ile
# baslayan adlar derleme/arac gurultusudur: yuruyusten sessizce atlanir, satir uretmez (bugunku davranis).
_SKILL_KUR_HARIC_DIZIN = ("__pycache__",)   # `paket` de bunu kullanir (TEK YER)
_SKILL_KUR_BEYAZ_KOK = ("SKILL.md",)
_SKILL_KUR_BEYAZ_DIZIN = {"references": ".md", "scripts": ".py"}
_SKILL_KUR_NOT = ("  NOT: Cowork ve claude.ai bu klasoru OKUMAZ; orada `python hafiza.py paket` ile "
                  "paketi uret, claude.ai -> Customize -> Skills -> Upload skill ile yukle.")
# `--help` sonundaki kod satirlari README'nin kod kumeleriyle `faz0/readme_mutanti.py` KAPI-3
# tarafindan karsilastirilir: sozlesmenin TEK KAYNAGI bunlardir (satirlarda baska rakam YOK).
_SKILL_KUR_KODLAR = ("CIKIS KODLARI: 0 kuruldu ya da zaten kurulu · 1 kurulum olcumu tutmadi (kurulmadi) · "
                     "2 kullanim hatasi, kaynakta dizin baglantisi ya da hedefte FARKLI bir kurulum var (hicbir sey degismez) · "
                     "3 dosya sistemi yazmaya izin vermedi (kurulum tamamlanmadi) ya da beklenmeyen hata (hukum yok)")
_FS_ENGEL_KODLARI = (_errno.EACCES, _errno.EPERM, _errno.EROFS)


def _skill_kaynak_dizini():
    """(kaynak, hata): motorun KENDI `skill/` dizini (`<...>/skill/`) ve orasi gercekten bir skill
    dizini mi? `skill-kur` ve `paket` AYNI kaynagi okur (TEK YER)."""
    kaynak = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if (os.path.isfile(os.path.join(kaynak, "SKILL.md"))
            and os.path.isfile(os.path.join(kaynak, "scripts", "hafiza.py"))):
        return kaynak, None
    return kaynak, ("HATA: kaynak skill dizini degil: %s (SKILL.md ve scripts/hafiza.py yok — motor "
                    "tek basina kopyalanmis olabilir; depodaki/paketteki skill/ dizininden kos)" % kaynak)


def _engel_dizin(e):
    """Bir yazma hatasinin ENGEL OLAN yeri: (1) hatadaki yollardan VAR OLAN ve yazilamayan ilki (salt-okunur
    hedef dosya/dizin kendisi), yoksa (2) bu yollarin ust dizinlerinden var olan ve yazilamayan ilki
    (salt-okunur `.claude`), bulunamazsa ilk yolun ust dizini. OLCULDU 30 Eyl 2026: `mkdtemp` hatasindaki
    `filename` VAR OLMAYAN gecici bir addir — engel olan onun ust dizinidir."""
    yollar = [p for p in (getattr(e, "filename2", None), getattr(e, "filename", None))
              if isinstance(p, (str, os.PathLike))]
    for p in yollar:
        if os.path.lexists(p) and not os.access(p, os.W_OK):
            return os.path.abspath(p)
    adaylar = [os.path.dirname(os.path.abspath(p)) for p in yollar]
    for d in adaylar:
        if os.path.isdir(d) and not os.access(d, os.W_OK):
            return d
    return adaylar[0] if adaylar else "?"


def _dosya_sistemi_hukmu(komut, engel, yol_ipucu):
    """`skill-kur` / `paket` icin DOSYA SISTEMI hukmu (exit 3). Genel yakalayici (`_guvenli_calistir`)
    bu iki komutun baglaminda ILGISIZ iki sey basiyordu (OLCULDU 30 Eyl 2026, salt-okunur
    `~/.claude`): proje `kapi`sini ve VAR OLMAYAN gecici dosyaya chmod onerisi. Burada ENGEL OLAN
    yer gosterilir; genel yakalayicinin sozlesmesi (diger komutlar icin) DEGISMEZ."""
    sys.stderr.write(
        "HATA: IZIN/DOSYA SISTEMI HATASI — %s tamamlanamadi.\n"
        "  Engel olan yer: %s\n"
        "  Bu bir ARAC kusuru degil; dosya sisteminin hukmudur.\n"
        "  CIKIS YOLU:  chmod u+w %s        (Windows:  attrib -r %s ya da yazma izni ver)  ya da %s\n"
        % (komut, engel, engel, engel, yol_ipucu))
    return 3


def _skill_kur_baglanti_mi(p):
    """symlink VEYA Windows junction (islink junction'i gormez)."""
    if os.path.islink(p):
        return True
    try:
        return bool(os.lstat(p).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, OSError):
        return False


def _skill_kur_tum(dizin):
    """{goreli yol: mutlak yol}: `dizin` altindaki NOKTA ile baslamayan ve `_SKILL_KUR_HARIC_DIZIN` disindaki HER dosya
    (beyaz liste UYGULANMADAN). Kurulu hedefin ve kopyanin envanteri bununla olculur: beyaz liste yalniz KAYNAGA
    uygulanir; hedefi de ona gore suzmek, eski (kara liste donemi) kurulumdaki sizintiyi GORUNMEZ kilardi."""
    out = {}
    for r0, d0, f0 in os.walk(dizin):
        d0[:] = [d for d in d0 if d not in _SKILL_KUR_HARIC_DIZIN and not d.startswith(".")]
        for f in f0:
            if not f.startswith("."):
                p = os.path.join(r0, f)
                out[_rel(p, dizin)] = p
    return out


def _skill_kur_beyaz_mi(rel):
    """BEYAZ LISTE (TEK YER): kokte `SKILL.md` · `references/*.md` · `scripts/*.py` (tek seviye); baska hicbir sey."""
    parca = rel.split("/")
    if len(parca) == 1:
        return rel in _SKILL_KUR_BEYAZ_KOK
    uzanti = _SKILL_KUR_BEYAZ_DIZIN.get(parca[0])
    return len(parca) == 2 and uzanti is not None and parca[1].endswith(uzanti)


def _skill_kur_dosyalar(dizin):
    """Paketin/kurulumun KAYNAK kumesi {goreli yol: mutlak yol} = beyaz liste. `skill-kur` ve `paket` AYNI fonksiyonu
    kullanir (TEK YER)."""
    return {r: p for r, p in _skill_kur_tum(dizin).items() if _skill_kur_beyaz_mi(r)}


def _skill_kur_disarida_bildir(dizin, kd):
    """GIZLENEMEZ KIL: beyaz liste disinda kalan HER dosya stdout'a `DISARIDA BIRAKILDI: <rel> (beyaz liste disi)` diye
    basilir; cikis kodu DEGISMEZ. `paket` ve `skill-kur` ikisi de cagirir."""
    for rel in sorted(set(_skill_kur_tum(dizin)) - set(kd)):
        print("DISARIDA BIRAKILDI: %s (beyaz liste disi)" % rel)


def _skill_kur_sha(p):
    return sha_dosya(p).upper()


def _skill_kur_fark(kd, hedef, sha_k):
    """(ayni_mi, sebep): kurulu `hedef` kaynakla BAYT-BAYTA ayni mi? Hedef gercek bir dizin
    (baglanti/dosya DEGIL) olmali; `scripts/hafiza.py` SHA'si ve suzulmus envanter esit."""
    if _skill_kur_baglanti_mi(hedef) or not os.path.isdir(hedef):
        return False, "hedef gercek bir dizin degil (symlink/baglanti ya da dosya)"
    m = os.path.join(hedef, "scripts", "hafiza.py")
    try:
        if not os.path.isfile(m):
            return False, "hedefte scripts/hafiza.py yok (hafiza-kur kurulumu degil)"
        if _skill_kur_sha(m) != sha_k:
            return False, "scripts/hafiza.py SHA'si farkli"
        hd = _skill_kur_tum(hedef)
        if set(hd) != set(kd):
            return False, "envanter farkli (kaynakta olup kuruluda olmayan: %d · kuruluda "\
                          "olup kaynakta olmayan: %d)" % (len(set(kd) - set(hd)), len(set(hd) - set(kd)))
        kotu = [r for r in kd if _skill_kur_sha(kd[r]) != _skill_kur_sha(hd[r])]
    except OSError as e:
        return False, "okunamadi: %s" % e
    return (not kotu), ("icerigi farkli dosya: %s" % ", ".join(sorted(kotu)[:3]) if kotu else "")


def _skill_kur_olc(kd, kopya, sha_k):
    """KURULUM OLCUMU: kopya uzerinde, yerine konmadan ONCE. Tutmayan ayagin adi (None = tuttu):
    (i) motor bit-bit · (ii) envanter + her dosya bayt-esit · (iii) kopyadaki motor `surum` ile
    KENDI SHA'sini kaynakla ayni basiyor."""
    m = os.path.join(kopya, "scripts", "hafiza.py")
    if not os.path.isfile(m) or _skill_kur_sha(m) != sha_k:
        return "(i) kopyadaki scripts/hafiza.py kaynakla bit-bit ayni DEGIL"
    kp = _skill_kur_tum(kopya)
    if set(kp) != set(kd) or any(_skill_kur_sha(kp[r]) != _skill_kur_sha(kd[r]) for r in kd):
        return "(ii) kopya envanteri suzulmus kaynakla ayni DEGIL"
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", m, "surum"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except (OSError, subprocess.TimeoutExpired):
        return "(iii) kopyadaki motor `surum` KOSULAMADI"
    g = re.search(r"^sha256\s+([0-9A-Fa-f]{64})", r.stdout or "", re.M)
    if r.returncode != 0 or not g or g.group(1).upper() != sha_k:
        return "(iii) kopyadaki motor `surum` KENDI SHA'sini kaynakla ayni basmiyor"
    return None


def _skill_kur_yedekle(hedef, yedek_kok):
    """Eski hedefi OLDUGU GIBI (baglantiysa baglanin KENDISI, izlenmeden) yedek altina TASIR.
    SILME YOK. Yedek `skills/` ALTINDA OLAMAZ: Claude Code orada SKILL.md bulan her
    klasoru skill olarak yukler."""
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    d, n = os.path.join(yedek_kok, ts), 1
    while os.path.lexists(d):
        n += 1
        d = os.path.join(yedek_kok, "%s-%d" % (ts, n))
    os.makedirs(d)
    yol = os.path.join(d, _SKILL_KUR_AD)
    os.replace(hedef, yol)
    return yol


def _skill_kur_yerlestir(kd, hedef, taban, sha_k, var):
    """Atomik kurma: `<taban>` (skills/ DEGIL) altinda gecici kopya -> ORADA olc -> (varsa eski
    hedefi yedege tasi) -> rename. Olcum tutmazsa hedefe DOKUNULMAZ. (kod, yedek_yolu)."""
    os.makedirs(taban, exist_ok=True)
    gecici = tempfile.mkdtemp(prefix=".hafiza-kur-kur-", dir=taban)
    try:
        kopya = os.path.join(gecici, _SKILL_KUR_AD)
        for rel, p in kd.items():
            h = os.path.join(kopya, *rel.split("/"))
            os.makedirs(os.path.dirname(h), exist_ok=True)
            shutil.copyfile(p, h)
        ayak = _skill_kur_olc(kd, kopya, sha_k)
        if ayak:
            print("KURULUM OLCUMU TUTMADI — kurulmadi: %s" % ayak)
            return 1, None
        yedek = _skill_kur_yedekle(hedef, os.path.join(taban, "hafiza-kur-yedek")) if var else None
        os.makedirs(os.path.dirname(hedef), exist_ok=True)
        try:
            os.replace(kopya, hedef)
        except OSError as e:
            if yedek:
                os.replace(yedek, hedef)
            if getattr(e, "errno", None) in _FS_ENGEL_KODLARI:
                raise               # dosya sistemi hukmu: `cmd_skill_kur` exit 3 + ENGEL OLAN DIZIN ile soyler
            print("KURULUM OLCUMU TUTMADI — kurulmadi: yerine konamadi (%s)" % e)
            return 1, None
        return 0, yedek
    finally:
        _gecici_sil(gecici)


def _skill_kur_cakisma(kd, hedef, sha_k, guncelle):
    """Hedef VAR: 0 (ZATEN KURULU) · 2 (farkli, `--guncelle` yok: HICBIR SEY degismez) ·
    None (farkli + `--guncelle`: yedekleyip kurmaya devam)."""
    ayni, sebep = _skill_kur_fark(kd, hedef, sha_k)
    if ayni:
        print("ZATEN KURULU: %s\n  sha256 %s · %d dosya\n  HICBIR DOSYAYA YAZILMADI."
              % (hedef, sha_k, len(kd)))
        print(_SKILL_KUR_NOT)
        return 0
    if guncelle:
        return None
    try:
        kurulu = _skill_kur_sha(os.path.join(hedef, "scripts", "hafiza.py"))
    except OSError:
        kurulu = "okunamadi"
    print("CATISMA: hedefte FARKLI bir kurulum var: %s\n  sebep       : %s\n  kaynak sha  : %s\n"
          "  kurulu sha  : %s\n  HICBIR SEY DEGISMEDI. Degistirmek icin `skill-kur --guncelle` "
          "(eski kurulum yedege TASINIR, silinmez)." % (hedef, sebep, sha_k, kurulu))
    return 2


def cmd_skill_kur(a):
    """skill-kur [--proje <kok>] [--guncelle] — bu skill'i Claude Code'un skill klasorune KOPYALAR
    ve OLCER. Kaynak: motorun kendi dizininin ustu (`<...>/skill/`). Hedef: `~/.claude/skills/
    hafiza-kur/` (`--proje`: `<kok>/.claude/skills/hafiza-kur/`). Cikis: 0 kuruldu/zaten kurulu ·
    1 olcum tutmadi (kurulmadi) · 2 kullanim/catisma · 3 dosya sistemi yazmaya izin vermedi."""
    kaynak, hata = _skill_kaynak_dizini()
    if hata:
        print(hata)
        return 2
    bagli = _paket_baglantilar(kaynak)
    if bagli:
        # KALEM 2 bagimsiz inceleme bulgusu (1 Eki 2026): `os.walk` bagli dizine inmez; `skill-kur` bunu `paket` gibi
        # REDDETMEZSE (beyaz listedeki `references/` baglantiysa) eksik kurulum exit 0 ile "KURULDU" derdi ve
        # DISARIDA satiri da uretemezdi (iceri hic inilmedigi icin) — sessiz eleme.
        print("HATA: kaynakta dizin baglantisi (symlink/junction) var: %s — skill-kur onlari izlemez ve SESSIZCE "
              "dusururdu; gercek dizine cevir" % ", ".join(bagli))
        return 2
    kok = os.path.abspath(a.proje) if a.proje else os.path.expanduser("~")
    if not os.path.isdir(kok) or kok == "~":
        print("HATA: %s dizini yok: %s" % ("--proje" if a.proje else "ev", kok))
        return 2
    taban = os.path.join(kok, ".claude")
    hedef = os.path.join(taban, "skills", _SKILL_KUR_AD)
    kd, sha_k = _skill_kur_dosyalar(kaynak), _skill_kur_sha(os.path.join(kaynak, "scripts", "hafiza.py"))
    _skill_kur_disarida_bildir(kaynak, kd)
    try:
        return _skill_kur_uygula(a, kd, sha_k, taban, hedef)
    except OSError as e:
        if getattr(e, "errno", None) not in _FS_ENGEL_KODLARI:
            raise
        ipucu = "baska bir --proje <kok> ver" if a.proje else "baska bir kokle dene: --proje <kok>"
        return _dosya_sistemi_hukmu("skill-kur", _engel_dizin(e), ipucu)


def _skill_kur_uygula(a, kd, sha_k, taban, hedef):
    """`cmd_skill_kur`un yazan kismi (dosya sistemi hatasi yakalanmak uzere ayrildi)."""
    var = os.path.lexists(hedef)
    if var:
        kod = _skill_kur_cakisma(kd, hedef, sha_k, a.guncelle)
        if kod is not None:
            return kod
    yeni_skills = not os.path.isdir(os.path.join(taban, "skills"))
    kod, yedek = _skill_kur_yerlestir(kd, hedef, taban, sha_k, var)
    if kod:
        return kod
    print("KURULDU: %s\n  sha256 %s · %d dosya" % (hedef, sha_k, len(kd)))
    if yedek:
        print("  ESKI KURULUM YEDEKTE (silinmedi): %s" % yedek)
    if yeni_skills:
        print("  skills/ dizini bu komutla YENI acildi — acik oturumda /reload-skills gerekebilir.")
    print(_SKILL_KUR_NOT)
    return 0


# ------------------------------------------------------------------ paket
# IS_EMRI_URUN_HAZIRLIK.md KALEM 1+2 (30 Eyl 2026, Onur kilidi): `.skill` uretimi motorda (stdlib
# zipfile; bash+zip GEREKMEZ). Kaynak ve SUZGEC `skill-kur` ile AYNI ve TEK yerdedir
# (`_skill_kur_dosyalar`; ikinci suzgec YAZILMAZ). Bu bir KOMUTTUR, kapi degil: hukum cagrisi
# (`fail`) KULLANILMAZ. `paketle.sh` bunu CAGIRIR ve kendi iki kapisini (motor bit-bit · envanter)
# aynen kosar; o kapilar bu komutun KENDI olcumunden BAGIMSIZDIR (`faz0/paket_mutanti.py`).
_PAKET_AD = "hafiza-kur.skill"
_PAKET_TARIH = (1980, 1, 1, 0, 0, 0)        # zip'in alabilecegi en erken an: URETIM ANI paketi DEGISTIRMEZ
_PAKET_IZIN = 0o100644 << 16                # duz dosya rw-r--r--: kaynaktaki mod bitleri paketi DEGISTIRMEZ
# claude.ai kaydi aciklamayi 500. KARAKTERDE SESSIZCE KIRPIYOR: 30 Eyl 2026'da GERCEK yuklemede
# olculdu (713 karakterlik aciklama kayittan sonra 500. karakterde, kelime ortasinda bitti;
# kaybolan kisim otomatik tetik KOSULUYDU). Destek belgesindeki "200" sinirinin uygulanmadigi
# da ayni yuklemede olculdu. Claude Code tarafinin siniri ayridir (1.536) ve bu kapidan ETKILENMEZ.
_PAKET_ACIKLAMA_SINIRI = 500
_PAKET_KODLAR = ("CIKIS KODLARI: 0 paket uretildi ve olculdu · 1 uretim sonrasi olcum tutmadi (paket "
                 "BIRAKILMAZ) · 2 kullanim hatasi ya da kaynakta dizin baglantisi var · 3 dosya sistemi "
                 "yazmaya izin vermedi (paket uretilmedi) ya da beklenmeyen hata (hukum yok)")


def _yaml_blok_govdesi(satirlar):
    """Blok skalarin satirlari (girinti kirpilmis); sonraki anahtarda durur. Satir SONU BOSLUKLARI
    ICERIKTIR (YAML) ve KIRPILMAZ: kirpmak uzunlugu eksik sayip >500 aciklamayi gecirirdi (bagimsiz
    tur 30 Eyl 2026: 504 gercek, 496 sayildi). Desteklenmeyen bicim (girintide sekme, girintiyi asan
    yalniz-bosluk satiri) None = OLCULEMEDI."""
    govde = []
    for s in satirlar:
        if s.strip() and not s[:1].isspace():
            break                                          # sonraki anahtar
        govde.append(s)
    dolu = [s for s in govde if s.strip()]
    if any("\t" in s[:len(s) - len(s.lstrip())] for s in dolu):
        return None                                        # girintide sekme YAML'de gecersiz
    girinti = (len(dolu[0]) - len(dolu[0].lstrip(" "))) if dolu else 0     # girintiyi ILK dolu satir belirler (YAML)
    if any(len(s) - len(s.lstrip(" ")) < girinti for s in dolu):
        return None                                        # ilk satirdan az girintili satir: YAML hatasi
    if any(len(s) > girinti for s in govde if not s.strip()):
        return None                                        # girintiyi asan yalniz-bosluk satiri: icerik mi bos mu belirsiz
    cikti = [s[girinti:] if s.strip() else "" for s in govde]
    while cikti and not cikti[-1]:
        cikti.pop()
    return cikti


def _yaml_katla(satirlar):
    """Katlanmis (`>`) skalar: dolu satirlar ARASINDA tek bosluk, her bos satir icin bir satir sonu."""
    deger, onceki_bos = "", False
    for i, s in enumerate(satirlar):
        if not s:
            deger, onceki_bos = deger + "\n", True
            continue
        deger += (" " if i and not onceki_bos else "") + s
        onceki_bos = False
    return deger


def _yaml_blok_degeri(baslik, satirlar):
    """YAML blok skalarinin (`>`/`>-`, `|`/`|-`) degeri; desteklenmeyen bicim (`+` korumasi,
    girinti gostergesi, katlanmis blokta daha girintili satir) None = OLCULEMEDI."""
    g = re.match(r"([>|])(-?)[ \t]*(?:#.*)?$", baslik)
    if not g:
        return None
    govde = _yaml_blok_govdesi(satirlar)
    if govde is None or (g.group(1) == ">" and any(s[:1].isspace() for s in govde)):
        return None                                        # "daha girintili" satirlar: katlanma kurali farkli
    deger = _yaml_katla(govde) if g.group(1) == ">" else "\n".join(govde)
    return deger if (g.group(2) == "-" or not govde) else deger + "\n"


def _yaml_duz_gecersiz(deger):
    """Duz (tirnaksiz) skalar STRING degilse ya da YAML'de gecersizse True: bos · null/bool/sayi/tarih
    tek sozcuk (YAML 1.1) · `: ` iceren (eslem) · `- ` / `? ` ile baslayan."""
    if not deger or re.search(r":(\s|$)", deger) or re.match(r"[-?](\s|$)", deger):
        return True
    return " " not in deger and (deger.lower() in ("~", "null", "true", "false", "yes", "no", "on", "off", "y", "n")
                                 or re.match(r"[-+.]?[0-9.]", deger) is not None)


def _yaml_tek_satir_degeri(ilk, sonraki):
    """Tirnakli ya da duz TEK SATIRLIK skalar; cok satirli/bos/ankrajli/string-olmayan bicim None.
    Devam satiri kontrolu BOS SATIRLARI ATLAR (duz skalarda bos satirdan sonraki girintili satir devamdir)."""
    dolu = next((x for x in sonraki if x.strip()), "")
    if not ilk or ilk[0] in "&*!%@`[{|>" or dolu[:1].isspace():
        return None
    if ilk[0] == '"':
        try:
            deger = json.loads(ilk)
        except ValueError:
            return None
        return deger if (isinstance(deger, str) and deger) else None
    if ilk[0] == "'":
        ic = ilk[1:-1] if len(ilk) > 1 and ilk.endswith("'") else None
        return None if (not ic or "'" in ic.replace("''", "")) else ic.replace("''", "'")
    deger = re.split(r"\s#", ilk, maxsplit=1)[0].rstrip()
    if _yaml_duz_gecersiz(deger):
        return None
    return deger


def _skill_aciklama(md):
    """SKILL.md on-maddesindeki (frontmatter) `description` DEGERI, YAML kurallariyla; okunamazsa
    None. Desteklenen: blok skalar (`>-` vb.), tirnakli ya da duz tek satir. Baska her sey None =
    OLCULEMEDI — temiz SAYILMAZ (paket olcumu bunu KIRMIZI sayar)."""
    m = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", md.replace("\r\n", "\n").lstrip(chr(0xFEFF)), re.S)
    if not m:
        return None
    satirlar = m.group(1).split("\n")
    bulunan = [(i, g) for i, g in ((i, re.match(r"description[ \t]*:[ \t]*(.*)$", s))
                                   for i, s in enumerate(satirlar)) if g]
    if len(bulunan) != 1:
        return None       # anahtar YOK ya da YINELENMIS: hangisinin gecerli oldugu ayristiriciya gore degisir
    i, g = bulunan[0]
    ilk = g.group(1).strip()
    if ilk[:1] in (">", "|"):
        return _yaml_blok_degeri(ilk, satirlar[i + 1:])
    return _yaml_tek_satir_degeri(ilk, satirlar[i + 1:])


def _paket_karakter_sayisi(a):
    """claude.ai'nin sayimi (UTF-16 birimi mi, kod noktasi mi) OLCULEMEDI: 30 Eyl 2026 ornegi yalniz
    BMP'ydi. MUHAFAZAKAR olan sayilir — UTF-16 birimi (kod noktasindan hicbir zaman az degil). BMP-disi
    karakter (emoji) yoksa ikisi AYNIDIR (Turkce harflerin hepsi BMP'dedir)."""
    return len(a.encode("utf-16-le")) // 2


def _paket_aciklama_ayagi(skill_md_bayt):
    """(v) ayagi: SKILL.md aciklamasi sinirda mi? Tutmayan ayagin adi ya da None. Bos aciklama da
    KIRMIZIDIR (otomatik tetik kosulu yok demek)."""
    a = _skill_aciklama(skill_md_bayt.decode("utf-8", "replace"))
    if a is None or not a.strip():
        return "(v) SKILL.md on-maddesinden `description` OKUNAMADI ya da BOS (olculemeyen sey temiz sayilmaz)"
    n = _paket_karakter_sayisi(a)
    if n > _PAKET_ACIKLAMA_SINIRI:
        return ("(v) SKILL.md aciklamasi %d karakter (UTF-16 birimi) > %d: claude.ai kaydi 500. karakterde "
                "SESSIZCE kirpiyor (30 Eyl 2026'da gercek yuklemede olculdu; kirpilan kisim otomatik tetik "
                "kosulunu tasiyordu) — aciklamayi kisalt, ayrintiyi govdeye tasi"
                % (n, _PAKET_ACIKLAMA_SINIRI))
    return None


def _paket_yaz(kd, yol):
    """Suzulmus kaynagi `yol`a DETERMINIST zip olarak yazar: sirali ad, sabit tarih/izin/sistem,
    satir sonu cevirimi YOK (bayt-birebir). SIKISTIRMA YOK (saklanmis giris): deflate ciktisi zlib
    surumune/derlemesine baglidir — OLCULDU 30 Eyl 2026, ayni kaynaktan Python 3.12 ile 3.14 FARKLI
    bayt uretti; saklanmis giris paketi HER makinede ve her Python'da bayt-birebir yapar."""
    import zipfile    # ice alinir: ust satirlar KAYMASIN (fail() satir numaralari sabotaj raporunun anahtari)
    with zipfile.ZipFile(yol, "w", zipfile.ZIP_STORED) as z:
        for rel in sorted(kd):
            zi = zipfile.ZipInfo(rel, date_time=_PAKET_TARIH)
            zi.create_system = 3                           # Windows'ta varsayilan 0: platforma bagli bayt olmasin
            zi.external_attr = _PAKET_IZIN
            with open(kd[rel], "rb") as f:
                veri = f.read()
            z.writestr(zi, veri, compress_type=zipfile.ZIP_STORED)


def _paket_olc(kd, yol, sha_k):
    """PAKET OLCUMU: uretimden SONRA, yerine konmadan ONCE; zip'ten GERI OKUNANLAR kaynakla
    karsilastirilir. Tutmayan ayagin adi (None = tuttu): (i) zip olarak acilir + CRC · (ii) envanter
    = suzulmus kaynak (eksik/fazla/yinelenen ad yok) · (iii) motor bit-bit · (iv) her dosya
    bayt-esit · (v) SKILL.md aciklamasi <= sinir · (vi) uye SIRASI ve sabit alanlar (tarih/sistem/izin/
    saklanmis giris) beklenen: determinizmin on kosullari iki uretimi karsilastirmadan da olculur."""
    import zipfile
    try:
        with zipfile.ZipFile(yol) as z:
            if z.testzip() is not None:
                return "(i) zip CRC bozuk"
            adlar = z.namelist()
            if len(adlar) != len(set(adlar)) or set(adlar) != set(kd):
                return "(ii) paket envanteri suzulmus kaynakla ayni DEGIL"
            sabit = {(i.date_time, i.create_system, i.external_attr, i.compress_type) for i in z.infolist()}
            if adlar != sorted(adlar) or sabit != {(_PAKET_TARIH, 3, _PAKET_IZIN, zipfile.ZIP_STORED)}:
                return "(vi) uye sirasi ya da sabit alanlar (tarih/sistem/izin/sikistirma) beklenenden farkli: paket determinist DEGIL"
            veri = {n: z.read(n) for n in adlar}
    except (OSError, zipfile.BadZipFile) as e:
        return "(i) paket zip olarak okunamadi: %s" % e
    if hashlib.sha256(veri["scripts/hafiza.py"]).hexdigest().upper() != sha_k:
        return "(iii) paketteki scripts/hafiza.py kaynakla bit-bit ayni DEGIL"
    for n in sorted(adlar):
        with open(kd[n], "rb") as f:
            if veri[n] != f.read():
                return "(iv) paketteki %s kaynakla bayt-esit DEGIL" % n
    return _paket_aciklama_ayagi(veri["SKILL.md"])


def _paket_cikti_yolu(kaynak, cikti):
    """`--cikti` verilmediyse `<depo>/hafiza-kur.skill` (depo duzeni: `<depo>/skill/`); skill dizini
    baska yerden kosuluyorsa (kurulu/paketten acilmis) gecerli dizin."""
    if cikti:
        return os.path.abspath(cikti)
    if os.path.basename(kaynak) == "skill":
        return os.path.join(os.path.dirname(kaynak), _PAKET_AD)
    return os.path.join(os.getcwd(), _PAKET_AD)


def _paket_yol_hatasi(kaynak, yol):
    """Kullanim hatasi (exit 2) sebebi ya da None."""
    if os.path.isdir(yol):
        return "--cikti bir DIZIN: %s (dosya yolu ver)" % yol
    d = os.path.dirname(yol)
    if not os.path.isdir(d):
        return "cikti dizini yok: %s" % d
    while True:                    # samefile: buyuk/kucuk harf duyarsiz dosya sistemlerinde (macOS/Windows) da dogru
        if os.path.samefile(d, kaynak):
            return "cikti kaynak skill/ dizininin ICINDE: %s (paket kendini icine alirdi)" % yol
        ust = os.path.dirname(d)
        if ust == d:
            return None
        d = ust


def _paket_baglantilar(kaynak):
    """Kaynaktaki (suzgecin DISINDA kalan) DIZIN BAGLANTILARI (symlink/junction). `os.walk` bagli dizini
    izlemez ve paket onu SESSIZCE dusururdu (eski `zip -r` izliyordu; iki kapi da ayni yuruyusu kullandigi
    icin YESIL basardi — bagimsiz tur 30 Eyl 2026). Bulunursa `paket` ve `skill-kur` REDDEDER (exit 2)."""
    bulunan = []
    for r0, d0, _f0 in os.walk(kaynak):
        d0[:] = [d for d in d0 if d not in _SKILL_KUR_HARIC_DIZIN and not d.startswith(".")]
        bulunan += [_rel(os.path.join(r0, d), kaynak) for d in d0
                    if _skill_kur_baglanti_mi(os.path.join(r0, d))]
    return sorted(bulunan)


def _paket_gecici_sil(gecici):
    try:
        os.remove(gecici)
    except FileNotFoundError:
        pass
    except OSError as e:
        print("  NOT: gecici dosya silinemedi (elle sil): %s (%s)" % (gecici, e))


def cmd_paket(a):
    """paket [--cikti <yol>] — `skill/` dizininden claude.ai / Cowork icin `.skill` paketini (zip)
    URETIR ve OLCER. Varsayilan cikti `<depo>/hafiza-kur.skill`. Gecici ada yazilir, olculur, sonra
    yerine konur: olcum tutmazsa paket BIRAKILMAZ (var olan dosyaya dokunulmaz). Cikis: 0 uretildi ·
    1 olcum tutmadi · 2 kullanim/kaynakta dizin baglantisi · 3 dosya sistemi yazmaya izin vermedi."""
    kaynak, hata = _skill_kaynak_dizini()
    if hata:
        print(hata)
        return 2
    yol = _paket_cikti_yolu(kaynak, a.cikti)
    sebep = _paket_yol_hatasi(kaynak, yol)
    if sebep:
        print("HATA: %s" % sebep)
        return 2
    baglanti = _paket_baglantilar(kaynak)
    if baglanti:
        print("HATA: kaynakta dizin baglantisi (symlink/junction) var: %s — paket onlari izlemez ve SESSIZCE "
              "dusururdu; gercek dizine cevir" % ", ".join(baglanti))
        return 2
    kd = _skill_kur_dosyalar(kaynak)
    _skill_kur_disarida_bildir(kaynak, kd)
    sha_k = _skill_kur_sha(os.path.join(kaynak, "scripts", "hafiza.py"))
    gecici = "%s.%d.tmp" % (yol, os.getpid())           # AYNI dizin: rename atomik
    try:
        _paket_yaz(kd, gecici)
        ayak = _paket_olc(kd, gecici, sha_k)
        if ayak:
            print("PAKET OLCUMU TUTMADI — paket BIRAKILMADI: %s" % ayak)
            return 1
        os.replace(gecici, yol)
    except OSError as e:
        if getattr(e, "errno", None) not in _FS_ENGEL_KODLARI:
            raise
        return _dosya_sistemi_hukmu("paket", _engel_dizin(e), "baska bir yol ver: --cikti <yol>")
    finally:
        _paket_gecici_sil(gecici)
    with open(yol, "rb") as f:
        paket_sha = hashlib.sha256(f.read()).hexdigest().upper()
    print("PAKETLENDI: %s\n  sha256 %s · %d dosya · %d bayt\n  motor sha256 %s (zip'ten geri okundu, "
          "kaynakla bit-bit)" % (yol, paket_sha, len(kd), os.path.getsize(yol), sha_k))
    print("  YUKLE: claude.ai -> Customize -> Skills -> Upload skill -> %s" % os.path.basename(yol))
    return 0


# ---------------------------------------------------------------- main

# ==== ADRES DEFTERI (P2) BASLANGIC ====
# ======================================================================
# ADRES DEFTERI (P2) -- `hafiza.py adres` (besli-paket/IS_EMRI_P2_ADRES_DEFTERI.md, TASARIM §2 P2 + §6, Onur kilidi 6-7 Eki 2026)
#
# NE: izlenen kod dosyalarindaki TANIMLARIN (sinif/arayuz/kayit/enum, metot/fonksiyon, ok-fonksiyon atamasi, alan/sabit) adres
#     defteri `arsiv/hafiza/ADRES.tsv` + sorgu (`adres <ad>`: tanim + cagiranlar · `--mahalle <onek>`). Dort dil: Python (`ast`,
#     kesin) · C# · Dart · TypeScript/JavaScript (stdlib desen/dengeleme; AST kadar kesin DEGIL).
# KISIT (§6 kabul olcutu): bu blok YALNIZ `cmd_adres`ten cagrilir; `kapi/derle/devral/not/isir`e HIC baglanmaz (H20 = P5, ayri is).
#     Hicbir fonksiyon CC > 20 ya da > 80 satir degil. Ortak `fail`/`F`/`N`/`O` hukum kanallari BILEREK kullanilmaz.
# YONTEM (desen tabanli diller): (1) metinden yorum + dize + (JS) regex literali BOSALTILIR (uzunluk ve satir sonlari korunur);
#     (2) `{`/`}` eslesmesi; (3) her kapsayici govdesi bildirim-bildirim gezilir (govde icine INILMEZ): baslik = `;` / govde `{` /
#     (TS/JS) ASI satir sonu'na kadar; (4) baslik, ic ice parantez ICERIGI bosaltilmis bir ISKELETE cevrilip dil basina bir
#     desen listesiyle siniflandirilir. Baslangic satiri = ADIN gectigi satir; bitis = govde `}` ya da `;` satiri.
# ======================================================================

_ADRES_DEFTER = "ADRES.tsv"
_ADRES_BICIM = "1"
_ADRES_AYRAC = " > "                      # ASCII konsol cikti kisiti (IS_EMRI KISIT 3): tek yer
_ADRES_UZANTI = {".py": "py", ".pyw": "py", ".cs": "cs", ".dart": "dart", ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".cts": "ts",
                 ".js": "ts", ".jsx": "ts", ".mjs": "ts", ".cjs": "ts"}
_ADRES_DIL_SIRA = ("py", "cs", "dart", "ts")
_ADRES_JSX = frozenset((".tsx", ".jsx", ".js"))                  # bu uzantilarda JSX maskesi (dil kodu `tsx`)
_ADRES_DISI_UZANTI = frozenset((
    ".java", ".kt", ".kts", ".go", ".rs", ".swift", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".m", ".mm", ".rb", ".php",
    ".scala", ".lua", ".pl", ".pm", ".r", ".jl", ".ex", ".exs", ".erl", ".hs", ".clj", ".cljs", ".groovy", ".sh", ".bash",
    ".ps1", ".sql", ".vue", ".svelte", ".zig", ".nim", ".v", ".sol", ".tf", ".pyi", ".fs", ".fsx", ".vb", ".razor",
    ".cshtml", ".astro", ".coffee", ".ml", ".mli", ".elm"))
# GOMULU / URETILMIS paket dosyalari (P2.1 KALEM 3): izlenmis olsalar bile TARANMAZ. TEK TABLO (README bunu aynen yazar); atlama
# `--kur` basliginda VE konsolda BEYAN edilir (sessiz atlama yok). Dizinler: yolun HERHANGI bir seviyesinde ayni adli dizin BILESENI
# (`src/build_tools/` eslesmez); sonekler: dosya adinin sonu. Buyuk/kucuk harf DUYARLI. Dizin sonekten once sayilir (`.yarn/x.cjs` -> .yarn).
_ADRES_ATLA_DIZIN = frozenset((".yarn", "node_modules", "vendor", "dist", "build"))
_ADRES_ATLA_SONEK = (".min.js", ".cjs")
_ADRES_DOSYA_TAVAN = 8 * 1024 * 1024
_ADRES_TANIM_TAVAN = 30
_ADRES_CAGIRAN_TAVAN = 30
_ADRES_MAHALLE_TAVAN = 60
_ADRES_YAKIN_ADET = 5
_ADRES_YAKIN_ADAY = 20000
_ADRES_SATIR_TAVAN = 20                   # bir cagiran grubunda en cok bu kadar satir no
_ADRES_BENZER_TAVAN = 10                  # `BENZER AD` listesinde en cok bu kadar tanim satiri
_ADRES_KODLAR = ("CIKIS KODLARI: 0 bulundu / kuruldu; 1 bulunamadi, defter YOK ya da BOZUK, ya da defter BAYAT (cevap yine "
                 "basilir); 2 kullanim hatasi; 3 arac kusuru (ornegin git cagrisi basarisiz)")


# ---------------------------------------------------------------- tembel kurulum (YUKLEME ANI ETKISI YOK)
# Modul yuklenirken adres koduna ait HICBIR desen DERLENMEZ, HICBIR desen tablosu kurulmaz, ast/bisect/difflib/warnings alinmaz.
# Bu blokta modul duzeyinde yalniz sunlar vardir: def/class; saf literal (str/int/frozenset/tuple); tembel vekil nesneleri
# (`_ad_re(...)` cagrilari: yalniz kaynak metni ve bayragi SAKLAR, re.compile ILK nitelik erisiminde calisir); ilk cagrida
# dolan bos onbellek sozlukleri. Yani yuklemede "adres kodu calismaz" ifadesi su demektir: vekil nesneleri kurulur, desen
# derlenmez, hata firlatabilecek bir sey calismaz. Yuklenirken patlayan bir adres kusuru `kapi`yi da dusururdu (TASARIM 6).
# Her sey ILK `adres` cagrisinda kurulur; ondan once adres koduna dokunulmaz.

_AD_RE_NITELIK = ("match", "search", "fullmatch", "sub", "subn", "split", "finditer", "findall", "pattern", "flags", "groups",
                  "groupindex")


class _AdRe:
    """Tembel regex vekili: ilk nitelik erisiminde `re.compile` eder ve derlenmis desenin niteliklerini ORNEGE yazar (sonraki
    cagrilar `__getattr__`e ugramaz). Gecersiz desen YUKLEMEDE degil, ilk KULLANIMDA patlar."""

    def __init__(self, kaynak, bayrak):
        self._k = kaynak
        self._b = bayrak

    def __getattr__(self, ad):
        if ad.startswith("_"):
            raise AttributeError(ad)
        d = re.compile(self._k, self._b)
        for a in _AD_RE_NITELIK:
            setattr(self, a, getattr(d, a))
        return getattr(d, ad)


def _ad_re(kaynak, bayrak=0):
    return _AdRe(kaynak, bayrak)


# ---------------------------------------------------------------- metin yardimcilari

_ADRES_SATIR_SONU = _ad_re(r"\r\n?")
_ADRES_SON_BOSLUK = _ad_re(r"(?<![ \t])[ \t]+(?=\n|\Z)")        # DOGRUSAL: her bosluk dizisi yalniz BASINDAN taranir


def _adres_bom(ham):
    """UTF-16/UTF-32 BOM'u varsa codec adi (UTF-32 LE BOM'u `ff fe 00 00`, UTF-16'nin BOM'una BENZER: once o sorulur)."""
    if ham[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return "utf-32"
    return "utf-16" if ham[:2] in (b"\xff\xfe", b"\xfe\xff") else None


def _adres_coz(ham):
    """Baytlar -> (metin, uyari). UTF-16/UTF-32 BOM'u cozulur; UTF-8 degilse latin-1 (bayt-bayt: ozet/iz KAYIPSIZ kalir) ve
    uyari `kodlama` doner. NUL baytli (ikili) icerik cagiranda `ikili` sayilir."""
    bom = _adres_bom(ham)
    if bom:
        return ham.decode(bom, "replace"), None
    try:
        return ham.decode("utf-8"), None
    except UnicodeDecodeError:
        return ham.decode("latin-1"), "kodlama"


def _adres_duzle(s):
    """Metin -> normallestirilmis metin: BOM yok · satir sonlari LF · satir sonu bosluklari yok · son satir sonu yok.
    Parmak izi ve dosya ozeti BU metinden hesaplanir: CRLF ya da satir sonu boslugu degisince iz DEGISMEZ."""
    s = s.replace("\ufeff", "")
    s = _ADRES_SON_BOSLUK.sub("", _ADRES_SATIR_SONU.sub("\n", s))
    return s[:-1] if s.endswith("\n") else s


def _adres_normalle(ham):
    """Baytlar -> normallestirilmis metin (kodlama coze + `_adres_duzle`)."""
    return _adres_duzle(_adres_coz(ham)[0])


def _adres_sha(metin):
    return hashlib.sha256(metin.encode("utf-8")).hexdigest()


def _adres_iz(satirlar, bas, bit):
    """Govde parmak izi: `bas..bit` satirlarinin SHA-256'sinin ilk 8 hex'i."""
    return _adres_sha("\n".join(satirlar[bas - 1:bit]))[:8]


# ---------------------------------------------------------------- bosaltma (yorum + dize)

_AD_BOS = _ad_re(r"[^\n]")
_AD_BOS_HEPSI = _ad_re(r".", re.S)               # maskede dize/yorum ICI satir sonlari da bosluk olur (ASI yaniltilmaz)
_AD_DESEN = {}  # type: dict
_AD_KAYIT = [None]  # type: list   # None: deligin KONUMU tutulmaz (tanim cikaricisi) · liste: `_ad_delik` her kapanan deligin (bas, bit) kod araligini ekler


def _ad_kayit(bas, bit):
    """Bir dize/JSX deliginin kod araligini (bas: ilk harf, bit: kapanis `}` ya da deligin SONU) kayda ekler (kayit aciksa)."""
    k = _AD_KAYIT[0]
    if k is not None:
        k.append((bas, bit))


def _ad_desen(kapanis, kacis, delik, tek_satir):
    """Dize ICERIGINDE aranan ozel konumlar. Gruplar: k kapanis · e kacis (atla) · h delik acilisi · n satir sonu
    (kapanmamis tek satirlik dize: orada KESILIR). Desenler anahtar basina bir kez derlenir."""
    anahtar = (kapanis, kacis, delik, tek_satir)
    d = _AD_DESEN.get(anahtar)
    if d is None:
        parca = (["(?P<e>%s)" % kacis] if kacis else []) + ["(?P<k>%s)" % kapanis]
        if tek_satir:
            parca.append(r"(?P<n>\n)")
        if delik:
            parca.append("(?P<h>%s)" % delik)
        d = _AD_DESEN[anahtar] = re.compile("|".join(parca), re.S)
    return d


def _ad_dize(t, i, desen, delik_ac):
    """t[i:] bir dizenin ICERIGI; kapanisin SONRASINI doner (kapanmamis tek satirlik dize satir sonunda biter)."""
    while True:
        m = desen.search(t, i)
        if m is None:
            return len(t)
        g = m.lastgroup
        if g == "k":
            return m.end()
        if g == "n":
            return m.start()
        i = delik_ac(t, m.end()) if g == "h" else m.end()


_AD_DELIK_PAR = _ad_re(r"[{}\"'`]")


def _ad_delik(t, i, ic_ac, par=_AD_DELIK_PAR, kolon=0):
    """Dize deligi (`${...}` / `{...}`) icinden: eslesen `}`'in SONRASI. Ic ice dizeler (TS: yorum/regex de) `ic_ac(t, konum)`
    ile atlanir; `par` ozel karakterleri secer. Kapanan delik `_ad_kayit`a (ilk harf, `}` konumu) olarak EKLENIR.
    `kolon` (1 Python f-dize · 2 C#; `par` `()[]:` de secer): parantez/kume DISINDAKI ilk `:` bicim belirtecinin basidir (`{x:N}`,
    `{x,10:D13}`), kayit araligi `:`da biter (belirtec kod DEGIL); C#'ta `::` (takma ad) belirtec baslatmaz; Python belirtecindeki
    `{..}` ayri delik cercevesidir. TEK GECIS: hicbir ic dize/delik ikinci kez taranmaz (ic ice derinlikte ustel sure olmaz)."""
    yigin = [[i, -1, 0, 0]]                           # delik cerceveleri: [bas, `:` konumu, parantez, kume]
    while True:
        m = par.search(t, i)
        if m is None:
            return len(t)
        c, i = m.group(), m.end()
        f = yigin[-1]
        if c == "{":
            if f[1] >= 0 and kolon == 1:
                yigin.append([i, -1, 0, 0])
            else:
                f[3] += 1
        elif c == "}":
            if f[3]:
                f[3] -= 1
            else:
                _ad_kayit(f[0], i - 1 if f[1] < 0 else f[1])
                yigin.pop()
                if not yigin:
                    return i
        elif c == ":":
            if f[1] < 0 and not (f[2] or f[3]):
                if kolon == 2 and t[i:i + 1] == ":":
                    i += 1
                else:
                    f[1] = m.start()
        elif c in "([":
            f[2] += 1
        elif c in ")]":
            f[2] -= 1
        else:
            i = max(ic_ac(t, m.start()), i)


def _ad_blok_yorum(t, m):
    j = t.find("*/", m.end())
    return len(t) if j < 0 else j + 2


_AD_DART_YB = _ad_re(r"/\*|\*/")


def _ad_dart_yorum(t, m):
    return _ad_dart_blok(t, m.end())


def _ad_dart_blok(t, i):
    """Dart blok yorumlari IC ICE olabilir; i = `/*`'dan SONRAKI konum."""
    d = 1
    while d:
        e = _AD_DART_YB.search(t, i)
        if e is None:
            return len(t)
        d += 1 if e.group() == "/*" else -1
        i = e.end()
    return i


# ---- C#
_AD_CS_CHAR = _ad_re(r"'(?:[^'\\\n]|\\[^\n][^'\n]*)'")
_AD_ANA_CS = _ad_re(r"(?P<yo>//[^\n]*)|(?P<yb>/\*)|(?P<pp>(?m:^)[ \t]*#[^\n]*)|(?P<ds>(?<![$@])[$@]*\"+)|(?P<ch>'(?:[^'\\\n]|\\[^\n][^'\n]*)')")


_AD_DELIK_PAR_CS = _ad_re(r"[{}\"'/]")
_AD_CS_ON = _ad_re(r'[$@]*"+')


def _ad_cs_ic(t, k):
    """Delik icinde `k`daki ozel karakter: yorum, karakter sabiti ya da dize (`$`/`@`/ham on ekiyle -> ana tarayiciyla AYNI yol)."""
    c = t[k]
    if c == "/":
        return _ad_yorum_son(t, k) if t[k + 1:k + 2] in ("/", "*") else k + 1
    if c == "'":
        m = _AD_CS_CHAR.match(t, k)
        return m.end() if m else k + 1
    j = k
    while j > 0 and t[j - 1] in "$@":
        j -= 1
    return _ad_cs_dize(t, _AD_CS_ON.match(t, j))


_AD_DELIK_PAR_CS_K = _ad_re(r"[(){}\[\]\"'/:]")


def _ad_cs_delik(t, i):
    if _AD_KAYIT[0] is None:                          # tanim maskesi: delik konumu tutulmaz, belirtec ayrimi gereksiz
        return _ad_delik(t, i, _ad_cs_ic, _AD_DELIK_PAR_CS)
    return _ad_delik(t, i, _ad_cs_ic, _AD_DELIK_PAR_CS_K, 2)


def _ad_cs_dize(t, m):
    on = m.group()
    nq = len(on) - len(on.rstrip('"'))
    dolar = "$" in on
    kacis = (r"\{\{|" if dolar else "")
    delik = r"\{" if dolar else None
    if "@" in on:                                     # ad-hoc birebir dize: `""` kacis, cok satirli
        i = m.start() + len(on) - nq + 1
        return _ad_dize(t, i, _ad_desen('"', kacis + '""', delik, False), _ad_cs_delik)
    if nq >= 3 and dolar:                             # ham interpolasyonlu dize (`$$"""..{{x}}.."""`): `$` sayisi kadar `{` deligi acar
        return _ad_dize(t, m.end(), _ad_desen('"' * nq, None, r"\{" * on.count("$"), False), _ad_cs_delik)
    if nq >= 3:                                       # ham dize: ayni sayida tirnakla kapanir
        j = t.find('"' * nq, m.end())
        return len(t) if j < 0 else j + nq
    if nq == 2:
        return m.end()
    return _ad_dize(t, m.end(), _ad_desen('"', kacis + r"\\.", delik, True), _ad_cs_delik)


def _ad_cs_ac(t, m, _u):
    g = m.lastgroup
    if g == "yb":
        return _ad_blok_yorum(t, m)
    return _ad_cs_dize(t, m) if g == "ds" else m.end()


# ---- Dart
_AD_ANA_DART = _ad_re(r"(?P<sb>\A#![^\n]*)|(?P<yo>//[^\n]*)|(?P<yb>/\*)|(?P<ds>(?:(?<![\w$])r)?(?:'''|\"\"\"|'|\"))")


def _ad_dart_dize(t, i, q, ham):
    kacis = None if ham else r"\\."
    delik = None if ham else r"\$\{|\$(?=[A-Za-z_])"
    return _ad_dize(t, i, _ad_desen(re.escape(q), kacis, delik, len(q) == 1), _ad_dart_delik)


_AD_DELIK_PAR_DART = _ad_re(r"[{}\"'/]")


def _ad_dart_ic(t, k):
    """Deligin icindeki yorum (`/`) ya da dize (`k` tirnakta): `r'..'` ham, `'''..'''` / `\"\"\"..\"\"\"` ucluk tirnak da tanir."""
    if t[k] == "/":
        if t[k + 1:k + 2] == "/":
            return _ad_yorum_son(t, k)
        return _ad_dart_blok(t, k + 2) if t[k + 1:k + 2] == "*" else k + 1
    q = t[k:k + 3] if t[k:k + 3] in ("'''", '"""') else t[k]
    on = t[k - 1:k]
    ham = on == "r" and not (t[k - 2:k - 1].isalnum() or t[k - 2:k - 1] in ("_", "$"))
    return _ad_dart_dize(t, k + len(q), q, ham)


_AD_DART_AD = _ad_re(r"[A-Za-z_]\w*")


def _ad_dart_delik(t, i):
    """`${...}` deligi ya da `$ad` basit ic ekleme (i `$`den hemen SONRA: ad harfleri dize kapanisini/kacisi icermez, tarama sonucu degismez)."""
    if t[i - 1] == "$":
        j = _AD_DART_AD.match(t, i).end()
        _ad_kayit(i, j)
        return j
    return _ad_delik(t, i, _ad_dart_ic, _AD_DELIK_PAR_DART)


def _ad_dart_ac(t, m, _u):
    g = m.lastgroup
    if g == "yb":
        return _ad_dart_yorum(t, m)
    if g == "yo" or g == "sb":
        return m.end()
    on = m.group()
    ham = on[:1] == "r"
    q = on[1:] if ham else on
    return _ad_dart_dize(t, m.end(), q, ham)


# ---- TypeScript / JavaScript
_AD_ANA_TS = _ad_re(r"(?P<sb>\A#![^\n]*)|(?P<yo>//[^\n]*)|(?P<yb>/\*)|(?P<t1>')|(?P<t2>\")|(?P<t3>`)|(?P<rx>/)")
_AD_ANA_TSX = _ad_re(r"(?P<sb>\A#![^\n]*)|(?P<yo>//[^\n]*)|(?P<yb>/\*)|(?P<t1>')|(?P<t2>\")|(?P<t3>`)|(?P<rx>/)|(?P<jx><)")
_AD_TS_SABLON = _ad_re(r"(?P<e>\\.)|(?P<k>`)|(?P<h>\$\{)", re.S)
_AD_RX_PAR = _ad_re(r"(?P<e>\\.)|(?P<s>\[)|(?P<c>\])|(?P<k>/)|(?P<n>\n)", re.S)
_AD_RX_BAYRAK = _ad_re(r"[A-Za-z]*")
_AD_RX_ONCE = frozenset("([{,;=:!&|?+-*%<>~^")
_AD_RX_SOZ = frozenset(("return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do",
                        "else", "yield", "await", "default"))
_AD_SON_KELIME = _ad_re(r"[A-Za-z_$][\w$]*\Z")


_AD_DELIK_PAR_TS = _ad_re(r"[{}\"'`/]")
_AD_DELIK_PAR_TSX = _ad_re(r"[{}\"'`/<]")


def _ad_yorum_son(t, k):
    """`//` ya da `/*` yorumunun (k) sonu."""
    satir = t[k + 1] == "/"
    j = t.find("\n" if satir else "*/", k + 2)
    return len(t) if j < 0 else (j if satir else j + 2)


def _ad_ts_ic(t, k, jsx=False):
    """Dize/sablon deligi icinde `k`daki ozel karakter: yorum, regex literali, JSX, dize ya da sablon -> SONRASI."""
    c = t[k]
    if c == "/":
        return _ad_yorum_son(t, k) if t[k + 1:k + 2] in ("/", "*") else _ad_rx(t, k)
    if c == "<":
        return _ad_jsx_dene(t, k) or k + 1
    if c == "`":
        return _ad_dize(t, k + 1, _AD_TS_SABLON, _ad_tsx_delik if jsx else _ad_ts_delik)
    return _ad_dize(t, k + 1, _ad_desen(c, r"\\.", None, True), None)


def _ad_ts_delik(t, i):
    return _ad_delik(t, i, _ad_ts_ic, _AD_DELIK_PAR_TS)


def _ad_rx_son(t, i):
    """Regex literalinin SONU (bayraklar dahil); sinif icindeki `/` bitirmez; kapanmamissa satir sonunda kesilir."""
    sinif = False
    while True:
        m = _AD_RX_PAR.search(t, i)
        if m is None:
            return len(t)
        g = m.lastgroup
        i = m.end()
        if g == "n":
            return m.start()
        if g == "s" or g == "c":
            sinif = g == "s"
        elif g == "k" and not sinif:
            return _AD_RX_BAYRAK.match(t, i).end()


def _ad_rx_paren(t, k):
    """`)` (k) bir `if/for/while/with (...)` basligini mi kapatiyor? (ardindan `/` regex literalidir)"""
    d, i = 0, k
    while i >= 0 and k - i < 2000:
        c = t[i]
        if c == ")":
            d += 1
        elif c == "(":
            d -= 1
            if d == 0:
                w = _AD_SON_KELIME.search(t, max(0, i - 8), len(t[:i].rstrip()))
                return w is not None and w.group() in ("if", "for", "while", "with")
        i -= 1
    return False


def _ad_rx_once(t, k):
    """`/`dan once gelen son anlamli harf (k) regex literalini baslatabilir mi?"""
    c = t[k]
    if c == ")":
        return _ad_rx_paren(t, k)
    if c in "+-":
        return t[k - 1:k] != c                         # `x++ / 2`: sonek, bolme
    if c == "!":
        return not (t[k - 1:k].isalnum() or t[k - 1:k] in ("_", "$", ")", "]"))     # `x! / y`: bolme
    if c in _AD_RX_ONCE:
        return True
    w = _AD_SON_KELIME.search(t, max(0, k - 12), k + 1)
    return w is not None and w.group() in _AD_RX_SOZ and t[w.start() - 1:w.start()] != "."


def _ad_geri(t, a):
    """t[:a] icindeki son bosluk-olmayan harfin konumu (yoksa -1)."""
    k = a - 1
    while k >= 0 and t[k].isspace():
        k -= 1
    return k


def _ad_rx(t, a, u=None):
    """`/` (a) regex literali mi, bolme mi? Onceki anlamli harf/sozcuge (`u`; yoksa geriye tarar) bakar; `</tag>` (JSX kapanisi)
    regex DEGILDIR."""
    if t[a - 1:a] == "<":
        return a + 1
    k = _ad_geri(t, a) if u is None else u
    if k >= 0 and not _ad_rx_once(t, k) and not (t[k] == "}" and "\n" in t[k:a]):      # `}` + satir sonu + `/`: yeni ifade
        return a + 1
    return _ad_rx_son(t, a + 1)


# ---- JSX (yalniz .tsx/.jsx/.js): eleman govdesi `0` yigini olur; metin icindeki ' " ` // /* ve { } maskeyi BOZMAZ
_AD_JSX_AD = _ad_re(r"(?:[^\W\d]|\$)[\w$.:-]*")
_AD_JSX_ETIKET = _ad_re(r"//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|/>|>|\{|['\"]")
_AD_JSX_COCUK = _ad_re(r"<(?=[/>$]|[^\W\d])|\{")
_AD_JSX_TUR = _ad_re(r"[<>]")
_AD_JSX_PAR = _ad_re(r"[()]")
_AD_JSX_DONUS = _ad_re(r":[^;\n=]*=>")
_AD_JSX_ONCE = frozenset("([{,;=:?&|!.+*%^~")
_AD_JSX_SOZ = frozenset(("return", "yield", "default", "case", "else", "do", "await", "throw", "typeof", "void", "in",
                         "instanceof", "delete"))
_AD_JSX_DERIN = 100
_AD_JSX_MEMO = {}  # type: dict   # {`<` konumu: eleman SONU ya da None}: ayni konum ayni metinde iki kez DENENMEZ (ustel sure yok)


def _ad_jsx_once_mi(t, k):
    """`<`den ONCEKI son anlamli harf (k) bir ifade BASLANGICI mi (JSX orada baslayabilir)?"""
    if t[k] == ">":
        return t[k - 1:k] == "="
    if t[k] in _AD_JSX_ONCE:
        return True
    w = _AD_SON_KELIME.search(t, max(0, k - 12), k + 1)
    return w is not None and w.group() in _AD_JSX_SOZ and t[w.start() - 1:w.start()] != "."


def _ad_jsx_ok_mi(t, r):
    """`<T>(x: T) => ..` / `<T>(x): U => ..`: `>` (r) ardindan dengeli `( )` ve `=>` (ya da `: .. =>`) — genel ok-fonksiyon/tur."""
    if t[r:r + 1] != ">":
        return False
    i = _ad_bosluk(t, r + 1, len(t))
    if t[i:i + 1] != "(":
        return False
    d = 0
    for e in _AD_JSX_PAR.finditer(t, i):
        d += 1 if e.group() == "(" else -1
        if d == 0:
            j = _ad_bosluk(t, e.end(), len(t))
            return t.startswith("=>", j) or _AD_JSX_DONUS.match(t, j) is not None
    return False


def _ad_jsx_ad_mi(t, a):
    """`<Ad ...` JSX etiketi mi, yoksa genel mi (`<T,>` · `<T extends` · `<T = x>` · `<const T` · `<T>(x) =>`)?"""
    g = _AD_JSX_AD.match(t, a + 1)
    if g is None or g.group() == "const":
        return False
    r = _ad_bosluk(t, g.end(), len(t))
    if t[r:r + 1] in (",", "=") or t.startswith("extends", r):
        return False
    return not _ad_jsx_ok_mi(t, r)


def _ad_jsx_basla_mi(t, a, u=None):
    """`<` (a) bir JSX elemani mi acar? Onceki anlamli harf/sozcuk (`u`) + `<Ad` ya da `<>`; genel (`<T,>(`) JSX DEGILDIR."""
    n = t[a + 1:a + 2]
    if n != ">" and not (n.isalpha() or n in ("_", "$")):
        return False
    k = _ad_geri(t, a) if u is None else u
    if k >= 0 and not _ad_jsx_once_mi(t, k):
        return False
    return n == ">" or _ad_jsx_ad_mi(t, a)


def _ad_jsx_tur(t, i):
    """`<Ad<A, B> x />`: Ad'dan sonraki dengeli tur argumani listesinin SONU (liste yoksa i)."""
    if t[i:i + 1] != "<":
        return i
    d = 0
    for e in _AD_JSX_TUR.finditer(t, i):
        if e.group() == "<":
            d += 1
        elif t[e.start() - 1:e.start()] != "=":
            d -= 1
            if d == 0:
                return e.end()
    return i


def _ad_jsx_etiket(t, i):
    """Acilis etiketinin sonu -> (konum, kendi kapanan mi) ya da None; etiket icindeki yorumlar atlanir."""
    while True:
        m = _AD_JSX_ETIKET.search(t, i)
        if m is None:
            return None
        g = m.group()
        if g == "/>" or g == ">":
            return m.end(), g == "/>"
        if g == "{":
            i = _ad_tsx_delik(t, m.end())
        elif g[:2] in ("//", "/*"):
            i = m.end()
        else:
            j = t.find(g, m.end())
            if j < 0:
                return None
            i = j + 1


def _ad_jsx_ad_kaydet(t, bas, ad):
    """Etiket adi (`<Kart ..>` · `</Kart>` · `<Ui.Kart>`, `bas`: ilk harf) GERCEK koddur (bilesen kullanimi = cagri): delik gibi kayda
    eklenir. Noktasiz ve KUCUK harfle baslayan ad (`<div>` · `<my-el>`) HTML ogesidir, kod DEGIL: `0` yiginda kalir."""
    if ad and ("." in ad or not "a" <= ad[0] <= "z"):
        _ad_kayit(bas, bas + len(ad))


def _ad_jsx_cocuk(t, i, derin, ad):
    """Eleman cocuklarinin sonu (kapanis etiketi dahil) ya da None; kapanis etiketi ACILIS ADIYLA eslesmezse JSX DEGILDIR."""
    while True:
        m = _AD_JSX_COCUK.search(t, i)
        if m is None:
            return None
        if m.group() == "{":
            i = _ad_tsx_delik(t, m.end())
        elif t[m.end():m.end() + 1] == "/":
            j = t.find(">", m.end())
            if j < 0 or t[m.end() + 1:j].strip() != ad:
                return None
            ic = t[m.end() + 1:j]
            _ad_jsx_ad_kaydet(t, m.end() + 1 + len(ic) - len(ic.lstrip()), ad)
            return j + 1
        else:
            i = _ad_jsx_son(t, m.start(), derin + 1)
            if i is None:
                return None


def _ad_jsx_son(t, a, derin):
    """JSX elemaninin (a: `<`) SONRASI; kapanmiyorsa None. Derinlik siniri asilirsa RecursionError: dosya `sozdizimi` diye
    GORUNUR atlanir (sessizce kod sanilmaz)."""
    if derin > _AD_JSX_DERIN:
        raise RecursionError("JSX ic ice derinligi %d'i asti" % _AD_JSX_DERIN)
    kayit = _AD_KAYIT[0]
    if a in _AD_JSX_MEMO:
        r, eski = _AD_JSX_MEMO[a]
        if kayit is not None and r is not None:
            kayit.extend(eski)                                     # bellekten donen eleman kayitlarini (delik · etiket adi) yine tasir
        return r
    n, r = len(kayit) if kayit is not None else 0, None
    if t[a + 1:a + 2] == ">":                                      # `<>` fragman: etiket yok, kapanis `</>`
        r = _ad_jsx_cocuk(t, a + 2, derin, "")
    else:
        g = _AD_JSX_AD.match(t, a + 1)
        e = _ad_jsx_etiket(t, _ad_jsx_tur(t, g.end())) if g else None
        if e is not None:
            r = e[0] if e[1] else _ad_jsx_cocuk(t, e[0], derin, g.group())
            if r is not None:
                _ad_jsx_ad_kaydet(t, g.start(), g.group())
    _AD_JSX_MEMO[a] = (r, kayit[n:] if kayit is not None else ())
    return r


def _ad_jsx_dene(t, a, u=None):
    """JSX elemani ise SONRASI, degilse 0."""
    return (_ad_jsx_son(t, a, 0) or 0) if _ad_jsx_basla_mi(t, a, u) else 0


def _ad_tsx_ic(t, k):
    return _ad_ts_ic(t, k, True)


def _ad_tsx_delik(t, i):
    return _ad_delik(t, i, _ad_tsx_ic, _AD_DELIK_PAR_TSX)


def _ad_ts_ac(t, m, u, jsx=False):
    g = m.lastgroup
    if g == "yo" or g == "sb":
        return m.end()
    if g == "yb":
        return _ad_blok_yorum(t, m)
    if g == "rx":
        return _ad_rx(t, m.start(), u)
    if g == "jx":
        return _ad_jsx_dene(t, m.start(), u) or m.end()
    return _ad_ts_ic(t, m.start(), jsx)


def _ad_tsx_ac(t, m, u):
    return _ad_ts_ac(t, m, u, True)


# ---- Python (YALNIZ cagiran taramasi icin maske: tanim cikaricisi `ast` kullanir)
_AD_ANA_PY = _ad_re(r"(?P<yo>#[^\n]*)|(?P<ds>(?:(?<!\w)[rRbBuUfF]{1,2})?(?:'''|\"\"\"|'|\"))")
_AD_DELIK_PAR_PY = _ad_re(r"[(){}\[\]\"'#:]")
_AD_PM_ONEK = "rRbBuUfF"


def _ad_pm_dize(t, i, q, on):
    """Python dizesinin ICERIGI (i); `on` = harf on eki. f-dizede `{..}` delik (`{{` kacis, `\\N{..}` adli karakter); kapanisin SONRASI."""
    on = on.lower()
    f = "f" in on
    kacis = r"\\." if not f else (r"\\[^{]|\{\{" if "r" in on else r"\\N\{[^}]*\}|\\[^{]|\{\{")
    return _ad_dize(t, i, _ad_desen(re.escape(q), kacis, r"\{" if f else None, len(q) == 1), _ad_pm_delik)


def _ad_pm_ic(t, k):
    """f-dize deligi icinde `k`daki ozel karakter: yorum (`#` ONCESINDE bosluk: `{x:#x}` bicim belirteci yorum DEGIL) ya da dize."""
    c = t[k]
    if c == "#":
        j = t.find("\n", k) if t[k - 1:k].isspace() else k + 1
        return len(t) if j < 0 else j
    j = k
    while j > 0 and k - j < 2 and t[j - 1] in _AD_PM_ONEK:
        j -= 1
    if j > 0 and (t[j - 1].isalnum() or t[j - 1] == "_"):
        j = k
    q = t[k:k + 3] if t[k:k + 3] in ("'''", '"""') else c
    return _ad_pm_dize(t, k + len(q), q, t[j:k])


def _ad_pm_delik(t, i):
    """f-dize deligi. `:` ARDINDAKI bicim belirteci (`{x:unicode}`) kod DEGILDIR (`_ad_delik` kolon=1): delik yalniz `:`a kadar;
    belirtectaki ic `{..}` yine koddur."""
    return _ad_delik(t, i, _ad_pm_ic, _AD_DELIK_PAR_PY, 1)


def _ad_pm_ac(t, m, _u):
    if m.lastgroup == "yo":
        return m.end()
    on = m.group()
    q = on.lstrip(_AD_PM_ONEK)
    return _ad_pm_dize(t, m.end(), q, on[:len(on) - len(q)])


_AD_DIL_AYAR = {"cs": (_AD_ANA_CS, _ad_cs_ac), "dart": (_AD_ANA_DART, _ad_dart_ac), "ts": (_AD_ANA_TS, _ad_ts_ac),
                "tsx": (_AD_ANA_TSX, _ad_tsx_ac), "py": (_AD_ANA_PY, _ad_pm_ac)}


_AD_YORUM_GRUP = frozenset(("yo", "yb", "pp", "sb"))


def _ad_maske_parca(seg, g, kod=False):
    """Tek bolgenin maskesi. Yorum: tamami bosluk. Dize: IC bosluk, acilis/kapanis tirnagi KALIR (ifade `"..."` ile
    bitiyor — ASI/yeni bildirim kararinin dayandigi son harf kaybolmasin). Regex literali: `0` yigini (bolme `/` kalir).
    `kod` (cagiran taramasi): dize ONEK HARFLERI (`f"..` `r'..` `rb"..`) dizenin parcasidir, bosluk olur (tanim maskesi: ayni)."""
    bos = _AD_BOS_HEPSI.sub(" ", seg)
    if g in _AD_YORUM_GRUP:
        return bos
    if g == "rx" or g == "jx":
        return seg if len(seg) == 1 else "0" * len(seg)
    p = len(seg) - len(seg.lstrip(_AD_HARF)) if kod and g == "ds" else 0
    if len(seg) - p >= 2 and seg[-1] in "\"'`":
        return bos[:p] + seg[p] + bos[p + 1:-1] + seg[-1]
    return bos


_AD_HARF = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_AD_DELIKSIZ_GRUP = frozenset(("yo", "yb", "pp", "sb", "rx", "ch"))      # bunlarin icinde interpolasyon deligi YOK


def _ad_delik_ayir(kayit, n, a, b, g):
    """`kayit[n:]` (bu bolgenin ac() cagrisinda kapanan delikler) icinden [a, b) bolgesindeki EN DIS delikler (artan; ic ice ya da
    ortusenler atilir). `kayit` n'e kirpilir: bir sonraki bolge kendi deliklerini yeniden toplar."""
    yeni = sorted(set(kayit[n:]))
    del kayit[n:]
    cikti, son = [], a
    for s, e in ([] if g in _AD_DELIKSIZ_GRUP else yeni):
        if s >= son and e <= b:
            cikti.append((s, e))
            son = e
    return cikti


def _ad_parca_ekle(parca, t, a, b, g, delikler, kod=False):
    """Bolge maskesini `parca`ya ekler; her deligin yerine (bas, bit) cifti konur (icerigi sonradan maskelenip yazilir)."""
    maske, p = _ad_maske_parca(t[a:b], g, kod), a
    for s, e in delikler:
        if g == "jx":                       # JSX `0` yigini sozcuk harfidir: delik sinirindaki `{` `}` bosluk olur (`0ad(` kod sanilmasin)
            maske = maske[:s - a - 1] + " " + maske[s - a:e - a] + " " + maske[e - a + 1:]
        parca += [maske[p - a:s - a], (s, e)]
        p = e
    parca.append(maske[p - a:])


def _ad_maske(t, ana, ac, delik_kod=False):
    """t ile AYNI uzunlukta: yorum ve dize bolgeleri bosaltilmis (satir sonlari korunur). `ac(t, m, u)`: `u` = `m`den ONCEKI son
    anlamli harfin konumu (yorumlar ATLANIR, yoksa -1): regex/JSX karari bir yorum satirindan ETKILENMEZ.
    `delik_kod`: dize/JSX ICINDEKI interpolasyon delikleri (`{..}` `${..}` `$ad`) GERCEK koddur: iceriklerine (ic ice yorum/dize
    maskelenerek, ozyinelemeli) dokunulmaz. Varsayilan False: tanim cikaricisi icin cikti BIT-BIT eskisi."""
    _AD_JSX_MEMO.clear()
    kayit = _AD_KAYIT[0] = [] if delik_kod else None
    parca, son, pos, u = [], 0, 0, -1
    while True:
        m = ana.search(t, pos)
        if m is None:
            break
        a = m.start()
        ara = t[son:a].rstrip()
        u = son + len(ara) - 1 if ara else u
        n = len(kayit) if delik_kod else 0
        b = max(ac(t, m, u), a + 1)
        parca.append(t[son:a])
        _ad_parca_ekle(parca, t, a, b, m.lastgroup, _ad_delik_ayir(kayit, n, a, b, m.lastgroup) if delik_kod else (), delik_kod)
        if m.lastgroup not in _AD_YORUM_GRUP:
            u = b - 1
        son = pos = b
    parca.append(t[son:])
    _AD_KAYIT[0] = None
    return "".join(x if x.__class__ is str else _ad_maske(t[x[0]:x[1]], ana, ac, True) for x in parca)


# ---------------------------------------------------------------- yapi: govde eslesmesi + satir indeksi

_AD_NL = _ad_re(r"\n")
_AD_BRC = _ad_re(r"[{}]")
_AD_BOSLUK = _ad_re(r"\s*")


def _ad_bosluk(m, i, b):
    """m[i:b] icinde ilk bosluk-olmayan konum (i >= b ise b)."""
    return b if i >= b else _AD_BOSLUK.match(m, i, b).end()
_AD_PAR = _ad_re(r"[()\[\]{}]")


class _AdMetin:
    """Bir dosyanin cikarim durumu: `m` bosaltilmis metin · `esl` {`{` konumu: eslesen `}` konumu} · `nl` satir sonu
    konumlari (satir numarasi icin) · `dil`."""
    __slots__ = ("m", "esl", "nl", "dil")


def _ad_esle(m):
    esl, yigin = {}, []
    for e in _AD_BRC.finditer(m):
        if e.group() == "{":
            yigin.append(e.start())
        elif yigin:
            esl[yigin.pop()] = e.start()
    for a in yigin:
        esl[a] = len(m)                                # eslesmeyen `{`: dosya sonuna kadar
    return esl


def _ad_hazirla(dil, metin):
    ana, ac = _AD_DIL_AYAR[dil]
    S = _AdMetin()
    S.dil = "ts" if dil == "tsx" else dil               # `tsx` = ayni dil + JSX maskesi
    S.m = _ad_maske(metin, ana, ac)
    S.nl = [e.start() for e in _AD_NL.finditer(metin)]       # satir sayimi ORIJINAL metinden (maskede dize ici \n yok)
    S.esl = _ad_esle(S.m)
    return S


def _ad_satir(S, konum):
    import bisect
    return bisect.bisect_left(S.nl, konum) + 1


def _ad_iskelet(h):
    """h ile AYNI uzunlukta: ic ice (), [], {} ICERIKLERI bosluk (satir sonlari korunur)."""
    cikti, yigin, son = [], 0, 0
    for e in _AD_PAR.finditer(h):
        k = e.start()
        if e.group() in "([{":
            if not yigin:
                cikti.append(h[son:k + 1])
                son = k + 1
            yigin += 1
        elif yigin:
            yigin -= 1
            if not yigin:
                cikti.append(_AD_BOS.sub(" ", h[son:k]))
                son = k
    cikti.append(_AD_BOS.sub(" ", h[son:]) if yigin else h[son:])
    return "".join(cikti)


def _ad_son_harf(m, j, alt):
    """m[alt:j] icindeki SON bosluk-olmayan harfin konumu (yoksa alt)."""
    k = j - 1
    while k > alt and m[k].isspace():
        k -= 1
    return k


# ---------------------------------------------------------------- bildirim gezisi (baslik -> govde -> siniflandirma)

_AD_ARA = _ad_re(r"[()\[\]{};]")
_AD_ARA_TS = _ad_re(r"[()\[\]{};\n]")
_AD_ATAMA = _ad_re(r"(?<![=!<>])=(?![=>])|=>")
_AD_KURUCU_LISTE = _ad_re(r"\)\s*:")
_AD_OPERATOR = _ad_re(r"\boperator\s*[^\s(\w]+")
_AD_SWITCH = _ad_re(r"\bswitch\s*\(\s*\)\s*\Z")
_AD_ASI_ON = frozenset(",=+-*/%&|^<?:.([{~")
_AD_ASI_ARKA = frozenset(".,?:=+-*/%&|^<([{>)];")
_AD_ASI_ON_SOZ = frozenset((
    "extends", "implements", "new", "typeof", "instanceof", "in", "of", "as", "satisfies", "await", "export", "default",
    "static", "function", "class", "interface", "enum", "import", "delete", "yield", "keyof", "is", "infer", "else", "do",
    "var", "let", "const"))
_AD_ASI_BAGLAM = frozenset(("of", "as", "satisfies", "is", "static", "keyof", "infer"))   # onunde operator varsa TANIMLAYICI (operand)
_AD_ASI_ISLEC = frozenset(",=+-*/%&|^<>?:.([!~")
_AD_ASI_ARKA_SOZ = frozenset(("extends", "implements", "in", "of", "instanceof", "as", "satisfies", "else", "catch",
                              "finally", "is"))
_AD_ASI_OZELLIK = frozenset(":?=,.;(){}<")
_AD_ILK_SOZ = _ad_re(r"[\w$]+")
_AD_AS_ONCE = _ad_re(r"\bas\s+\Z")


def _ad_asi_on(m, p):
    """Satir sonundaki sozcuk (`extends`, `new`, ...) ifadeyi surduruyor mu? `x.type` gibi uye erisimi sozcuk SAYILMAZ."""
    w = _AD_SON_KELIME.search(m, max(0, p - 20), p + 1)
    if w is None or w.group() not in _AD_ASI_ON_SOZ or m[w.start() - 1:w.start()] in (".", "#"):
        return False
    g, q = w.group(), _ad_geri(m, w.start())
    if g in _AD_ASI_BAGLAM and q >= 0 and m[q] in _AD_ASI_ISLEC:
        return False                                  # `x = of` / `exports.is = is`: sozcuk OPERAND (tanimlayici), ifadeyi bitirir
    return g != "const" or _AD_AS_ONCE.search(m, max(0, w.start() - 12), w.start()) is None      # `as const` ifadeyi BITIRIR


def _ad_asi_ark(m, q, b):
    """Sonraki satir (q) bir devam sozcugu (`extends`, `as`, ...) ile mi basliyor? Ozellik/metot adi (`in: x`, `of(..)`) DEGIL."""
    w = _AD_ILK_SOZ.match(m, q)
    if w is None or w.group() not in _AD_ASI_ARKA_SOZ:
        return False
    r = _ad_bosluk(m, w.end(), b)
    return r < b and m[r] not in _AD_ASI_OZELLIK


def _ad_asi(m, k, b, yeni_uye=False):
    """TS/JS: satir sonu (k) bildirimi bitiriyor mu? (otomatik noktali virgul: satir sonu bir operatorle/devam sozcugu ile
    bitiyorsa ya da sonraki satir bir operator/devam sozcugu ile basliyorsa ifade SURER). Sonek `x++` ifadeyi bitirir; satir
    basinda `++y` yeni ifadedir; atamasiz uye basligindan sonra `[` (hesaplanan ad / indeks imzasi) yeni uyedir."""
    p = k - 1
    while p >= 0 and m[p].isspace():
        p -= 1
    q = _ad_bosluk(m, k, b)
    if p < 0:
        return False
    if q >= b:
        return True
    if (m[p] in _AD_ASI_ON and not (m[p] in "+-" and m[p - 1:p] == m[p])) or (m[p] == ">" and m[p - 1:p] == "="):
        return False
    if m[q:q + 2] in ("++", "--") or (yeni_uye and m[q] in "[*"):
        return True
    return not (_ad_asi_on(m, p) or m[q] in _AD_ASI_ARKA or m[q:q + 2] == "!=" or _ad_asi_ark(m, q, b))


_AD_ACIK = _ad_re(r"=>|[<>]")


_AD_SAYI_SON = _ad_re(r"(?<![\w$])\d[\w.]*\Z")                  # `1<`, `0x1F<`: sayi sabiti tur adi DEGILDIR
_AD_UNMANAGED = _ad_re(r"unmanaged\s*\[[^\]]*\]\s*\Z")


def _ad_acik_mi(isk, k):
    """`<` (k) bir tur argumani listesi mi acar? Tanimlayiciya bitisik (`Foo<`) ya da `= <T>(` / `(<T>` gibi ifade basi;
    `1<<n` ve `a <= b` DEGIL."""
    p = isk[k - 1:k] if k else ""
    if isk[k + 1:k + 2] in ("<", "="):
        return False
    if p.isalnum() or p in ("_", "$") or isk[max(0, k - 9):k] == "delegate*":      # C# `delegate*<int, void>`
        return _AD_SAYI_SON.search(isk, max(0, k - 24), k) is None
    if p == "?" and (isk[k - 2:k - 1].isalnum() or isk[k - 2:k - 1] in ("_", "$")):     # TS `ad?<T>(x)` istege bagli yontem
        return True
    if p == "]" and _AD_UNMANAGED.search(isk, max(0, k - 80), k) is not None:      # C# `delegate* unmanaged[Cdecl]<..>`
        return True
    j = k - 1
    while j >= 0 and isk[j] in " \t\n\r":
        j -= 1
    n = isk[_AD_BOSLUK.match(isk, k + 1).end():][:1]
    if j < 0 or not (n.isalpha() or n in ("_", "$")):
        return False
    return isk[j] in "=(,:|&_$" or isk[j].isalnum()              # `= <T>(` · `(<T>` · `ad <T>(` (bosluklu tur argumani)


def _ad_aci(isk):
    """Baslikta ACIK kalan `<` (tur argumani) sayisi: `=>` sayilmaz. TS'de `function f<T extends { a: 1 }>(..)` ve
    `= <T extends { id: number }>(o) => {` basliklarinda `{` bir tur literalidir, govde DEGIL."""
    d = 0
    for e in _AD_ACIK.finditer(isk):
        g = e.group()
        if g == "<":
            d += _ad_acik_mi(isk, e.start())
        elif g == ">" and d:
            d -= 1
    return d


def _ad_acik_bosalt(isk):
    """isk ile AYNI uzunlukta: dengeli `<...>` (tur argumani) ICERIGI bosluk — her derinlikte; `=>` ve eslesmeyen `<`/`>`
    (karsilastirma) DOKUNULMAZ."""
    if "<" not in isk:
        return isk
    cikti, son, yigin = [], 0, []
    for e in _AD_ACIK.finditer(isk):
        g, k = e.group(), e.start()
        if g == "<":
            if _ad_acik_mi(isk, k):
                yigin.append(k)
        elif g == ">" and yigin:
            a = yigin.pop()
            if not yigin:
                cikti.append(isk[son:a + 1])
                cikti.append(_AD_BOS.sub(" ", isk[a + 1:k]))
                son = k
    cikti.append(isk[son:])
    return "".join(cikti)


_AD_TS_LIT_SOZ = frozenset(("is", "as", "satisfies", "extends", "keyof", "infer", "asserts"))
_AD_TS_OZELLIK = _ad_re(r"\s*(?:(?:public|private|protected|static|readonly|abstract|declare|override)\s+)*"
                            r"[\w$#]+\s*\??\s*:")
_AD_ATAMA_ESIT = _ad_re(r"(?<![=!<>])=(?![=>])")
_AD_TS_SINIF_IFADE = _ad_re(r"(?:=\s*(?:new\s+)?class\b|\bextends\s*class\b)[^{;=]*\Z|=\s*<[^=;]*>\s*\Z")
_AD_TS_TIP_TAKMA = _ad_re(r"\s*(?:(?:export|declare)\s+)*type\s+[\w$]+")
_AD_TS_KOSUL = _ad_re(r"(?<![=!<>])=(?![=>])[^;{}]*?(?:\?(?![.:])|\|\||&&)")
_AD_CONST_SOZ = _ad_re(r"\b(?:const|new)\s*\Z")


def _ad_oncesi_tur(isk):
    """isk `...<..>` ile bitiyorsa: acan `<` bir TUR ADINA bitisik mi (`o as Map<K, V> {` -> govde)? `const <T>{` literaldir."""
    d, k = 0, len(isk.rstrip()) - 1
    while k >= 0:
        c = isk[k]
        if c == ">":
            d += 1
        elif c == "<":
            d -= 1
            if d == 0:
                break
        k -= 1
    if k <= 0:
        return False
    w = _AD_SON_KELIME.search(isk, max(0, k - 12), k)
    return w is not None and w.group() not in ("const", "new")


def _ad_ifade_ts(m, i, k, p):
    """TS/JS: `{` (k) basliginda ifade/tur literali mi? `=> {` govdedir; `: {` `= {` `| {` ve tur konumundaki `=> {` literaldir."""
    w = _AD_SON_KELIME.search(m, max(i, p - 12), p + 1)
    if m[p] in ":|&<,=([?" or (w is not None and w.group() in _AD_TS_LIT_SOZ):
        return True
    isk = _ad_iskelet(m[i:k])
    return (_ad_aci(isk) > 0 or _AD_TS_SINIF_IFADE.search(isk) is not None or _AD_TS_TIP_TAKMA.match(isk) is not None
            or _AD_TS_KOSUL.search(_ad_acik_bosalt(isk)) is not None            # tur argumani ICI `= .. ? ..` (varsayilan tur) sayilmaz
            or (_AD_TS_OZELLIK.match(isk) is not None and _AD_ATAMA_ESIT.search(isk) is None))


def _ad_ifade_mi(S, i, k):
    """`{` (k) i..k basliginda bir IFADE/literal mi (True: blok govde DEGIL, atlanip `;`a kadar surulur)?"""
    m = S.m
    p = k - 1
    while p >= i and m[p].isspace():
        p -= 1
    if p < i:
        return False
    if S.dil == "ts":
        return _ad_ifade_ts(m, i, k, p)
    if m[p] in ",=([":
        return True                                    # her halde ifade (iskelet hesabi gerekmez: cok sayida `{}` dogrusal kalir)
    isk = _AD_OPERATOR.sub("operator", _ad_iskelet(m[i:k]))          # `operator []=(` atama DEGILDIR
    atama = _AD_ATAMA.search(isk) is not None
    if S.dil == "dart" and atama and _ad_kurucu_listesi_mi(isk):
        # Dart kurucu ilklendirici listesi: `switch (x) {` ve `const {` ifadedir; `T<..> {` / `as T? {` oncesi tur ise govdedir
        if _AD_SWITCH.search(isk) is not None or _AD_CONST_SOZ.search(isk) is not None:
            return True
        if m[p] == "?" and _AD_DART_NULL_TUR.search(isk) is not None:
            return False
        return (not _ad_oncesi_tur(isk)) if m[p] == ">" else m[p] in ",=([:?"
    return atama or m[p] in ",=(["


_AD_DART_NULL_TUR = _ad_re(r"\b(?:as|is)\s+!?\s*[\w.$<>,\[\]()\s?]*[\w>\])]\?\s*\Z")


def _ad_kurucu_listesi_mi(isk):
    """Baslikta `) :` kurucu ilklendirici listesini mi aciyor? (alan `x = c ? f(1) : () {` ucluk DEGILDIR: `=` once gelir)"""
    kl = _AD_KURUCU_LISTE.search(isk)
    if kl is None:
        return False
    ea = _AD_ATAMA_ESIT.search(isk)
    return ea is None or kl.start() < ea.start()


_AD_ARA_TSV = _ad_re(r"[()\[\]{};\n,]")


def _ad_virgul_bitirir(S, i, k):
    """TS arayuz govdesinde `,` (k) bir ayirici mi (parantez/suslu/tur argumani disinda)?"""
    return _ad_aci(_ad_iskelet(S.m[i:k])) == 0


def _ad_adim(S, i, b, k, c, d, uye):
    """Baslik taramasinda tek ozel karakter (`c`, konum `k`, parantez derinligi `d`) -> (derinlik, konum, son); son None ise
    tarama surer (`{` ifade/literal ise konum eslesen `}`ya atlar)."""
    if c in "([":
        return d + 1, k, None
    if c in ")]":
        return (d - 1 if d else 0), k, None
    if c == "}":
        return d, k, "}"
    if c == "{":
        if not d and not _ad_ifade_mi(S, i, k):
            return d, k, "{"
        return d, S.esl.get(k, b), None
    if d:
        return d, k, None
    if c == ";" or (c == "," and _ad_virgul_bitirir(S, i, k)):
        return d, k, ";"
    if c == "\n" and _ad_asi(S.m, k, b, uye and _AD_ATAMA_ESIT.search(S.m, i, k) is None):
        return d, k, "n"
    return d, k, None


def _ad_baslik(S, i, b, ust):
    """i'den baslayan bildirimin basligi -> (j, son). son: `{` govde acilisi · `;` · `n` (TS ASI satir sonu) ·
    `}` (eslesmeyen kapanis) · `e` (bolge sonu). Parantez/koseli icindeki ve ifade olan bloklar ATLANIR; TS arayuz govdesinde
    ust duzey `,` de uyeyi bitirir."""
    ts = S.dil == "ts"
    ara = _AD_ARA_TSV if ts and ust[3] == "interface" else (_AD_ARA_TS if ts else _AD_ARA)
    uye = ts and ust[2] == "uye"
    d, k = 0, i
    while True:
        e = ara.search(S.m, k, b)
        if e is None:
            return b, "e"
        d, k, son = _ad_adim(S, i, b, e.start(), e.group(), d, uye)
        if son:
            return k, son
        k = _ad_bosluk(S.m, k, b) if S.m[k:k + 1] == "\n" else k + 1   # bosluk dizisindeki satir sonlari AYNI hukmu verir: dizi tek adimda atlanir


def _ad_surer_mi(S, c, q, ust):
    """Govde kapanisindan sonraki `c` (konum q) bildirimi SURDURUR mu? C# ozellik ilklendiricisi `= ifade;` · TS coklu
    bildirim `var a = function () {}, b = ...;` · ucluk/zincir `x = c ? function () {} : f;` ve `function () {}.bind(t)`."""
    if S.dil == "cs":
        return c == "=" and S.m[q + 1:q + 2] not in ("=", ">")
    if S.dil != "ts":
        return False
    return (c == "," and ust[3] != "interface") or (c != "" and c in ":?.|&")


def _ad_devam(S, k, b, ust):
    """Govde kapanisindan (k) SONRA bildirim surer mi? -> (sonraki konum, bitis konumu). `;` yutulur; surerse (bkz.
    `_ad_surer_mi`) bildirim `;`/satir sonuna kadar uzar — araya giren ek bloklar da bildirimin PARCASIDIR."""
    while True:
        q = _ad_bosluk(S.m, k + 1, b)
        c = S.m[q:q + 1]
        if c == ";":
            return q + 1, k
        if not _ad_surer_mi(S, c, q, ust):
            return k + 1, k
        j, son = _ad_baslik(S, q + (c == ","), b, ust)
        if son != "{":
            return j + 1, j
        k = min(S.esl.get(j, b), b)


# ---------------------------------------------------------------- siniflandirma desenleri
# Baslik ISKELETI (`_ad_iskelet` + `_ad_acik_bosalt`): ic ice (), [], {} ve DENGELI `<...>` icerikleri bosluktur ->
# desenler tur argumanlarinin derinligini, `=>`'yi ve parametre listelerini gormez.

_N = r"(?:[^\W\d]|[$#@])[\w$]*"
_NP = _N + r"(?:\." + _N + r")*"
_G2 = r"\s*<\s*>\s*"                      # tur argumani listesi (iskelette icerigi bosluk); etrafinda bosluk SERBEST
_NS = r"(?![\w$])"                       # `\b` DEGIL: `$` ile biten adlar (RxJS `x$`) tam alinir
_AD_TUR_KW = {"class": "sinif", "interface": "arayuz", "struct": "yapi", "record": "kayit", "record class": "kayit",
              "record struct": "kayit", "enum": "enum", "namespace": "ad-alani", "module": "ad-alani",
              "global": "ad-alani", "mixin": "mixin", "extension": "uzanti", "type": "tip", "const": "sabit",
              "let": "alan", "var": "alan", "get": "ozellik", "set": "ozellik"}

# Desen TABLOLARI (formatlanmis desen stringleri + derlemeler) dil basina kurucu fonksiyonlarda, YEREL degiskenlerle kurulur;
# `_ad_tablo()` ilk cagrida kurup onbellekler. Modul duzeyinde yalniz SAF STRING parcalari kalir.

# ---- C#
_CS_MODW = ("public|private|protected|internal|static|virtual|override|abstract|sealed|async|extern|unsafe|new|partial|"
            "readonly|volatile|const|required|file|fixed|ref")
_CS_SP = r"(?:\s+|(?<=\*)\s*)"                          # tur ile ad arasi (`int *P`: `*` sonrasi bosluk serbest)
_CS_ARKA = r"(?=\s*(?:$|=>|where\b|:|=(?!=)))"
_CS_DIZI = r"(?:\s*\[\s*\])?"                                 # `fixed byte buf[16]`


def _ad_kural_cs():
    """C# kural tablosu: {(dil, baglam): kurallar}."""
    mod = r"(?:(?:%s)\s+)*" % _CS_MODW
    tip = (r"(?:ref\s+(?:readonly\s+)?)?(?!(?:%s|event|operator|implicit|explicit|return|using|class|struct|interface|"
           r"enum|namespace|record|this|base|where)\b|delegate\b(?!\s*\*))"
           r"(?:delegate\s*\*\s*(?:(?:managed|unmanaged)\s*(?:\[[^\]]*\]\s*)?)?%s|(?:\w+::)?(?:\w+|\(\s*\))(?:%s)?"
           r"(?:\s*\.\s*\w+(?:%s)?)*)(?:\s*(?:[?*]|\[[\s,]*\]))*" % (_CS_MODW, _G2, _G2, _G2))
    ei = r"(?:(?:\w+::)?\w+(?:%s)?\.)*" % _G2
    kap = (re.compile(r"%s(?P<kw>class|struct|interface|enum|record(?:\s+(?:class|struct))?|namespace)\s+(?P<ad>%s)"
                      % (mod, _NP)), None, "k")
    delegate = (re.compile(r"%sdelegate\s+%s\s+(?P<ad>%s)\s*(?:%s)?\(" % (mod, tip, _N, _G2)), "tip", "")
    uye = (
        kap, delegate,
        (re.compile(r"%s(?P<ad>~?%s)\s*\(\s*\)(?=\s*(?:$|=>|:))" % (mod, _N)), "kurucu", "c"),
        (re.compile(r"%s%s%s%s(?P<ad>%s)\s*(?:%s)?\(\s*\)%s" % (mod, tip, _CS_SP, ei, _N, _G2, _CS_ARKA)), "metot", ""),
        (re.compile(r"%sconst\s+%s\s+(?P<ad>%s)%s\s*(?:=|,|$)" % (mod, tip, _N, _CS_DIZI)), "sabit", "s"),
        (re.compile(r"%sevent\s+%s\s+%s(?P<ad>%s)\s*$" % (mod, tip, ei, _N)), "alan", "b"),
        (re.compile(r"%s%s%s%s(?P<ad>%s)\s*=>" % (mod, tip, _CS_SP, ei, _N)), "ozellik", ""),
        (re.compile(r"%s%s%s%s(?P<ad>%s)\s*$" % (mod, tip, _CS_SP, ei, _N)), "ozellik", "b"),
        (re.compile(r"%s(?:event\s+)?%s%s(?P<ad>(?!(?:this|operator)(?![\w$]))%s)%s\s*(?:=|,|$)"
                    % (mod, tip, _CS_SP, _N, _CS_DIZI)), "alan", "s"),
    )
    return {("cs", "dosya"): (kap, delegate), ("cs", "uye"): uye}


# ---- Dart
_DA_MODW = ("static|external|abstract|covariant|late|final|const|var|factory|get|set|operator|async|sync|on|extends|"
            "implements|with|import|export|part|library|typedef|class|enum|mixin|extension|return|new")
_DA_ARKA = r"(?=\s*(?:$|=>|:|=(?!=)|async\b|sync\b))"


def _ad_kural_dart():
    """Dart kural tablosu: {(dil, baglam): kurallar}."""
    fn = r"Function\s*(?:%s)?\s*\(\s*\)\??" % _G2                # `Function(int)` (iskelette parantez ici bos)
    tip = (r"(?!(?:%s)\b(?!\s*\.))(?:%s|[\w$]+(?:\s*\.\s*[\w$]+)*|\(\s*\))(?:%s)?(?:\s*\?)?(?:\s+%s)*"
           % (_DA_MODW, fn, _G2, fn))
    kap = (re.compile(r"(?:(?:abstract|base|final|interface|sealed|mixin|augment)\s+)*"
                      r"(?P<kw>class|enum|mixin|extension)(?![\w$])(?!\s*\()(?:(?<=extension)\s+type\b|(?<=mixin)\s+class\b)?(?:\s+const\b)?"
                      r"\s*(?P<ad>(?!on\b|extends\b|with\b|implements\b|const\b)%s)?" % _N), None, "k")
    ortak = (
        (re.compile(r"(?:import|export|part|library)(?![\w$])(?!\s*\()"), "-", "d"),
        kap,
        (re.compile(r"typedef\s+(?:%s\s+)?(?P<ad>%s)\s*(?:%s)?\s*(?:=|\()" % (tip, _N, _G2)), "tip", ""),
        (re.compile(r"(?:(?:static|external|abstract)\s+)*(?:%s\s+)?(?P<kw>get|set)\s+(?P<ad>%s)" % (tip, _N)), None, ""),
        (re.compile(r"(?:(?:const|external|factory)\s+)*(?P<cls>%s)\s*\.\s*(?P<ad>%s)\s*(?:%s)?\(\s*\)" % (_N, _N, _G2)),
         "kurucu", "n"),
        (re.compile(r"(?:(?:const|external|factory)\s+)*(?P<ad>%s)\s*\(\s*\)%s" % (_N, _DA_ARKA)), "kurucu", "c"),
        (re.compile(r"(?:(?:static|external|abstract)\s+)*(?:%s\s+)?\boperator(?![\w$])\s*(?P<ad>[^\s(]+)\s*\(" % tip), "fm", ""),
        (re.compile(r"(?:(?:static|external|abstract|covariant|late)\s+)*(?:%s\s+)?(?P<ad>%s)\s*(?:%s)?\(\s*\)%s"
                    % (tip, _N, _G2, _DA_ARKA)), "fm", ""),
        (re.compile(r"(?:(?:static|external)\s+)*const\s+(?:%s\s+)?(?P<ad>%s)\s*(?:=|,|$)" % (tip, _N)), "sabit", "s"),
        (re.compile(r"(?:(?:static|late|final|var|covariant|external|abstract)\s+)*(?:%s\s+)?(?P<ad>%s)\s*(?:=|,|$)"
                    % (tip, _N)), "alan", "s"),
    )
    return {("dart", "dosya"): ortak, ("dart", "uye"): ortak}


# ---- TypeScript / JavaScript
_TS_P = r"(?:(?:export|default|declare)\s+|@[\w.$]+\s*(?:\(\s*\)\s*)?)*"
_TS_ANOT = r"(?:\s*:(?=(?P<anot>(?:[^=]|=>)*))(?P=anot))?"      # ATOMIK (geri izleme yok: ic ice buyuk tur nesnesinde dogrusal)
_TS_ATAMA = r"\s*=(?![=>])\s*"
_TS_MOD = r"(?:(?:public|private|protected|static|abstract|override|readonly|declare|async|accessor)(?:\s+|(?=[*#])))*"
# DOGRUSALLIK: bosluk dizisi desende TEK yerde tuketilir (bitisik `\s*` ciftleri n^2, uclusu n^3 geri izleme verir; uzun bosluk
# = maskelenmis govde/yorum). Bu yuzden asagidaki parcalarin BASINDA bosluk yoktur; onlardan once `\s*` gelir.
_TS_GN = r"(?:<\s*>\s*)?"                                        # tur argumani listesi (iskelette icerigi bosluk)
_TS_ANOT_B = r"(?::(?=(?P<anot>(?:[^=]|=>)*))(?P=anot))?"       # _TS_ANOT'un basindaki bosluksuz hali (ATOMIK)


def _ad_kural_ts():
    """TypeScript/JavaScript kural tablosu: {(dil, baglam): kurallar}."""
    fn = (r"(?:async\s+)?(?:function\b|%s\(\s*\)\s*(?::[^=;]*?)?=>|%s\s*=>)" % (_TS_GN, _N))      # hep TS_ATAMA'dan SONRA
    dosya = (
        (re.compile(r"%s(?:(?:abstract|const)\s+)?(?P<kw>class|interface|enum|namespace|module)\s+"
                    r"(?P<ad>(?!extends\b|implements\b)%s)" % (_TS_P, _NP)), None, "k"),
        (re.compile(r"%s(?:abstract\s+)?(?P<kw>class|namespace|module|global)\s*(?:(?:'\s*'|\"\s*\")\s*)?"
                    r"(?:\s(?:extends|implements)\b[\s\S]*)?$" % _TS_P), None, "kb"),
        (re.compile(r"%s(?P<kw>type)\s+(?P<ad>%s)%s" % (_TS_P, _N, _NS)), None, ""),
        (re.compile(r"%s(?:async\s+)?function\b\s*(?:\*\s*)?(?P<ad>%s)\s*%s\(" % (_TS_P, _N, _TS_GN)), "fonksiyon", ""),
        (re.compile(r"%s(?:const|let|var)\s+(?P<ad>%s)%s%s%s%s" % (_TS_P, _N, _NS, _TS_ANOT, _TS_ATAMA, fn)), "fonksiyon", ""),
        (re.compile(r"%s(?P<kw>const|let|var)\s+(?P<ad>%s)%s" % (_TS_P, _N, _NS)), None, ""),
        (re.compile(r"(?:module\.)?exports\.(?P<ad>%s)%s%s" % (_N, _TS_ATAMA, fn)), "fonksiyon", ""),
        (re.compile(r"(?:module\.)?exports\.(?P<ad>%s)\s*=" % _N), "alan", ""),
        (re.compile(r"(?P<ad>%s\.prototype\.%s)%s(?:[\w$.]+%s)*%s" % (_N, _N, _TS_ATAMA, _TS_ATAMA, fn)), "metot", ""),
        (re.compile(r"(?P<ad>%s\.prototype\.%s)\s*=(?![=>])" % (_N, _N)), "alan", ""),
    )
    uye = (
        (re.compile(r"%s(?P<ad>constructor)\s*%s\(" % (_TS_MOD, _TS_GN)), "kurucu", ""),
        (re.compile(r"%s(?P<ad>%s)\s*(?:[?!]\s*)?%s=(?![=>])\s*%s" % (_TS_MOD, _N, _TS_ANOT_B, fn)), "metot", ""),
        (re.compile(r"%s(?:get|set)(?:\s+|(?=#))(?P<ad>%s)\s*%s\(" % (_TS_MOD, _N, _TS_GN)), "ozellik", ""),
        (re.compile(r"%s(?:\*\s*)?(?!new\s*%s\()(?P<ad>%s)\s*(?:\?\s*)?%s\(" % (_TS_MOD, _TS_GN, _N, _TS_GN)), "metot", "i"),
        (re.compile(r"%s(?:\*\s*)?(?P<ad>%s)\s*(?:\?\s*)?%s\(" % (_TS_MOD, _N, _TS_GN)), "metot", "j"),
        (re.compile(r"%s(?P<ad>%s)\s*(?:[?!]\s*)?(?::|=|$)" % (_TS_MOD, _N)), "alan", "s"),
    )
    return {("ts", "dosya"): dosya, ("ts", "uye"): dosya[:2] + uye}


_AD_TABLO = {}  # type: dict


def _ad_tablo():
    """-> (kurallar, dek, oge): sinif/uye desen tablolari. ILK cagrida kurulur (bir kez), sonra onbellekten; yukleme aninda
    HICBIR desen derlenmez. kurallar {(dil, baglam): kurallar} · dek {dil: bildirim oncesi sus (nitelik/dizi) deseni} ·
    oge enum ogesi adi deseni."""
    t = _AD_TABLO.get("t")
    if t is None:
        kurallar = {}
        for kur in (_ad_kural_cs, _ad_kural_dart, _ad_kural_ts):
            kurallar.update(kur())
        dek_at = re.compile(r"\s*(?:@\s*[\w.$]+(?:%s)?(?:\.[\w$]+)?(?:\(\s*\))?\s*)*" % _G2)
        dek = {"cs": re.compile(r"\s*(?:\[\s*\]\s*)*"), "dart": dek_at, "ts": dek_at}
        t = _AD_TABLO["t"] = (kurallar, dek, re.compile(_N.join(("(?P<ad>", ")"))))
    return t


def _ad_bay_red(bay, mm, son, ust):
    """Kural bayragi bu baglama UYMUYOR mu? b: yalniz `{` ile biten baslik · s: `{` ile BITMEYEN · d: dosya duzeyi · i: yalniz
    arayuz govdesi · j: arayuz DEGIL · c: kurucu adi kapsayiciyla ayni · n: `Sinif.ad` kurucusu (Dart)."""
    return (("b" in bay and son != "{") or ("s" in bay and son == "{") or ("d" in bay and ust[2] != "dosya")
            or ("i" in bay and ust[3] != "interface") or ("j" in bay and ust[3] == "interface")
            or ("c" in bay and mm.group("ad").lstrip("~") != ust[1]) or ("n" in bay and mm.group("cls") != ust[1]))


def _ad_ara(kurallar, isk, o, son, ust):
    """Iskelet `isk` (o'dan) icin ilk uyan kural -> (eslesme, tur, kapsayici kw) ya da None."""
    for desen, tur, bay in kurallar:
        mm = desen.match(isk, o)
        if mm is None or (bay and _ad_bay_red(bay, mm, son, ust)):
            continue
        kw = mm.groupdict().get("kw")
        kw = " ".join(kw.split()) if kw else None
        if tur == "fm":
            tur = "fonksiyon" if ust[2] == "dosya" else "metot"
        return mm, tur or _AD_TUR_KW.get(kw, "alan"), (kw if "k" in bay else None)
    return None


def _ad_siniflandir(S, i, j, son, ust):
    """[i,j) basligi -> (tur, ad, ad konumu, kapsayici kw) ya da None (taninmayan bildirim)."""
    isk = _ad_acik_bosalt(_ad_iskelet(S.m[i:j]))
    kurallar, dek, _oge = _ad_tablo()
    o = dek[S.dil].match(isk).end()
    r = _ad_ara(kurallar[(S.dil, ust[2])], isk, o, son, ust)
    if r is None or r[1] == "-":
        return None
    mm, tur, kap = r
    ad = mm.groupdict().get("ad")
    if ad and ".prototype." in ad:
        ad = ad.replace(".prototype.", ".")
    return tur, ad, (i + mm.start("ad") if ad else i + o), kap


def _ad_ust(S, kap, ad, ust):
    """Kapsayici govdesinin baglami: (ad oneki, kapsayici kisa adi, `dosya`|`uye`, kapsayici kw)."""
    ns = kap in ("namespace", "module", "global")
    if ns and S.dil == "cs":
        return ust                                     # C# ad alani nitelikli ada GIRMEZ (yol zaten modul)
    ctx = "dosya" if ns else "uye"
    if not ad:
        return (ust[0], "", ctx, kap)
    return (ust[0] + ad + ".", ad.split(".")[-1], ctx, kap)


_AD_AYRAC = _ad_re(r"[,;]")


def _ad_enum(S, a, b, ust, cikti):
    """Enum govdesi: her oge `sabit`; ogeler ISKELETTE (parantez/suslu/`<..>` icerigi bosaltilmis) `,` ile bolunur;
    Dart gelismis enum'da `;`'dan sonrasi uye bolgesidir."""
    z = _ad_acik_bosalt(_ad_iskelet(S.m[a:b]))
    _kurallar, dek, oge = _ad_tablo()
    i, n = 0, len(z)
    while True:
        i = _ad_bosluk(z, i, n)
        if i >= n:
            return
        e = _AD_AYRAC.search(z, i)
        j = e.start() if e else n
        mm = oge.match(z, dek[S.dil].match(z, i).end())
        if mm is not None and mm.end() <= j:
            cikti.append(("sabit", ust[0] + mm.group("ad"), _ad_satir(S, a + mm.start("ad")),
                          _ad_satir(S, _ad_son_harf(S.m, a + j, a + i))))
        if e and e.group() == ";" and S.dil == "dart":
            _ad_bolge(S, a + j + 1, b, (ust[0], ust[1], "uye", None), cikti)
            return
        i = j + 1


def _ad_icine(S, kap, ad, a, b, ust, cikti):
    if not ad and kap == "class" and S.dil == "ts":
        return                                         # adsiz sinif ifadesi: uyeleri ust duzey tanim DEGILDIR
    ust2 = _ad_ust(S, kap, ad, ust)
    if kap == "enum":
        _ad_enum(S, a, b, ust2, cikti)
    else:
        _ad_bolge(S, a, b, ust2, cikti)


def _ad_noktali(S, i, j, bitis):
    """`const f = () => {}` + (ayri satirda bile) `;`: ilkleyicili bildirimi `;` bitirir; `function f() {}` / `class A {}` ardindan
    `;` ise BOS ifadedir (bitise katilmaz)."""
    if _AD_ATAMA_ESIT.search(_ad_acik_bosalt(_ad_iskelet(S.m[i:j]))) is None:
        return bitis
    q = _ad_bosluk(S.m, bitis + 1, len(S.m))
    return q if S.m[q:q + 1] == ";" else bitis


def _ad_bildir(S, i, j, bitis, son, k, ust, cikti):
    """Tek bildirimi siniflandirir; tanimsa satirini ekler, kapsayiciysa govdesine iner."""
    if son != "{" and son != ";":
        bitis = _ad_son_harf(S.m, j, i)
    r = _ad_siniflandir(S, i, j, son, ust)
    if r is None:
        return
    tur, ad, ad_off, kap = r
    if son == "{" and not kap:
        bitis = _ad_noktali(S, i, j, bitis)
    if ad and not (S.dil == "cs" and kap == "namespace"):
        cikti.append((tur, ust[0] + ad, _ad_satir(S, ad_off), _ad_satir(S, bitis)))
    if kap and son == "{":
        _ad_icine(S, kap, ad, j + 1, k, ust, cikti)


def _ad_bolge(S, a, b, ust, cikti):
    """[a,b) bolgesindeki bildirimleri sirayla gezer (govde icine INILMEZ; yalniz kapsayicilarin govdesine)."""
    i = a
    while True:
        i = _ad_bosluk(S.m, i, b)
        if i >= b:
            return
        j, son = _ad_baslik(S, i, b, ust)
        if son == "{":
            k = min(S.esl.get(j, b), b)
            sonraki, bitis = _ad_devam(S, k, b, ust)
            _ad_bildir(S, i, j, bitis, son, k, ust, cikti)
            i = max(sonraki, j + 1)
            continue
        _ad_bildir(S, i, j, j, son, j, ust, cikti)
        if son == "e" or (son == "}" and ust[2] != "dosya"):
            return                                     # ust duzeyde eslesmeyen `}` taramayi KESMEZ (yarim duzenlenmis dosya)
        i = j + 1


# ---------------------------------------------------------------- Python (ast: kesin)

_AD_PY_ONB = {}  # type: dict


def _ad_py_turler():
    """-> (ice, tip): `ast` dugum siniflari; ILK cagrida kurulur (yukleme aninda `ast` alinmaz)."""
    t = _AD_PY_ONB.get("t")
    if t is None:
        import ast
        ice = tuple(getattr(ast, ad) for ad in ("If", "For", "AsyncFor", "While", "With", "AsyncWith", "Try", "TryStar", "Match")
                    if hasattr(ast, ad))          # TryStar (3.11) / Match (3.10): eski surumde yok
        t = _AD_PY_ONB["t"] = (ice, getattr(ast, "TypeAlias", ()))       # `type X = ...` (3.12)
    return t


def _ad_py_alt(d):
    """Ayni kapsamdaki (if/try/with/for/while/match) alt govdeler: duz liste."""
    alt = []
    for alan in ("body", "orelse", "finalbody"):
        alt += getattr(d, alan, None) or []
    for h in getattr(d, "handlers", None) or []:
        alt += h.body
    for c in getattr(d, "cases", None) or []:
        alt += c.body
    return alt


def _ad_py_atama(d, onek, cikti):
    import ast
    for h in (d.targets if isinstance(d, ast.Assign) else [d.target]):
        if isinstance(h, ast.Name):
            cikti.append(("sabit" if h.id.isupper() else "alan", onek + h.id, d.lineno, d.end_lineno))


def _ad_py_gez(govde, onek, sinifta, cikti):
    """Python tanimlari (ast). ACIK YIGIN ile gezer: ~1000'den uzun `elif` zinciri (ic ice `If`) RecursionError vermez."""
    import ast
    ice, tip = _ad_py_turler()
    yigin = [(iter(govde), onek, sinifta)]
    while yigin:
        it, on, sf = yigin[-1]
        d = next(it, None)
        if d is None:
            yigin.pop()
        elif isinstance(d, ast.ClassDef):
            cikti.append(("sinif", on + d.name, d.lineno, d.end_lineno))
            yigin.append((iter(d.body), on + d.name + ".", True))
        elif isinstance(d, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cikti.append(("metot" if sf else "fonksiyon", on + d.name, d.lineno, d.end_lineno))
        elif isinstance(d, (ast.Assign, ast.AnnAssign)):
            _ad_py_atama(d, on, cikti)
        elif tip and isinstance(d, tip):
            cikti.append(("tip", on + d.name.id, d.lineno, d.end_lineno))
        elif isinstance(d, ice):
            yigin.append((iter(_ad_py_alt(d)), on, sf))


def _ad_py(metin):
    import ast
    import warnings
    cikti = []
    with warnings.catch_warnings():                    # taranan kodun SyntaxWarning'i (gecersiz kacis dizisi...) motorun stderr'ine KARISMAZ
        warnings.simplefilter("ignore")
        govde = ast.parse(metin).body
    _ad_py_gez(govde, "", False, cikti)
    return cikti


def _adres_cikar(dil, metin):
    """Normallestirilmis metin -> [(tur, nitelikli ad, bas satiri, bitis satiri)]. YALNIZ `adres` komutundan cagrilir."""
    if dil == "py":
        return _ad_py(metin)
    S = _ad_hazirla(dil, metin)
    cikti = []
    _ad_bolge(S, 0, len(S.m), ("", "", "dosya", None), cikti)
    return cikti


# ---------------------------------------------------------------- dosya listesi + okuma + indeksleme

_ADRES_GIT_ORTAM_HARIC = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


def _adres_git(kok, *args, **kw):
    """`git -C kok ...` (yollar komut satirina DIZILMEZ — H14 dersi); baska deponun ortam degiskenleri susturulur; terminal istemi
    KAPALI (kismi klonda lazy-fetch bir kimlik istemine takilip asilmasin). `kw` subprocess.run'a gecer (P5: timeout, stdin)."""
    ortam = dict((k, v) for k, v in os.environ.items() if k not in _ADRES_GIT_ORTAM_HARIC)
    ortam["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(["git", "-C", kok] + list(args), capture_output=True, env=ortam, **kw)  # noqa: S603  # nosec B603


def _adres_git_dosyalari(kok):
    """Git'in IZLEDIGI dosyalar (`ls-files -z`; alt dizinde `kok`e GORELI)."""
    r = _adres_git(kok, "ls-files", "-z")
    if r.returncode != 0:
        oldur("git ls-files BASARISIZ (exit %d): %s" % (
            r.returncode, _ilk_satir_isaretli((r.stderr or b"").decode("utf-8", "replace").strip())), 3)
    return sorted(set(x.decode("utf-8", "replace") for x in r.stdout.split(b"\0") if x))


def _adres_git_icinde(kok):
    """`kok` bir git calisma agacinin ALT dizini mi (kok degil)? Git VAR ama okunamiyorsa (`dubious ownership`) 'git YOK' DENMEZ."""
    if not shutil.which("git"):
        return False
    r = _adres_git(kok, "rev-parse", "--is-inside-work-tree")
    hata = (r.stderr or b"").decode("utf-8", "replace")
    if r.returncode != 0 and ("dubious ownership" in hata or "safe.directory" in hata):
        oldur("git deposu OKUNAMADI (alt dizin): %s" % _ilk_satir_isaretli(hata.strip()), 3)
    return r.returncode == 0 and r.stdout.strip() == b"true"


def _adres_kok_git_mi(kok):
    """Taban git-koku sinamasiyla ayni uc kademe; FARKI: baska deponun `GIT_DIR`/`GIT_WORK_TREE` ortami susturulur (git'siz klasor
    `GIT_DIR` yuzunden 'git var' sanilmaz)."""
    if not shutil.which("git"):
        return False
    gitdir = os.path.join(kok, ".git")
    if os.path.exists(gitdir):
        return True
    r = _adres_git(kok, "rev-parse", "--show-toplevel")
    tepe = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
    n = lambda q: os.path.normcase(os.path.realpath(q))
    return bool(tepe) and n(tepe) == n(kok)


def _adres_baglanti_mi(p):
    """Dizin sembolik baglanti ya da Windows kavsagi (junction/reparse noktasi) mi? (izlenmez: dongu/ustel patlama)"""
    try:
        return os.path.islink(p) or bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def _adres_yol_metni(yol):
    """Dosya adi UTF-8'e KODLANAMIYORSA (Linux: gecersiz bayt -> yedek/surrogate karakter) git kipindeki gibi U+FFFD'ye cevrilir; dosya
    `okunamadi` diye BEYAN edilir, komut COKMEZ."""
    try:
        yol.encode("utf-8")
        return yol
    except UnicodeEncodeError:
        return os.fsencode(yol).decode("utf-8", "replace")


def _adres_fs_dosyalari(kok):
    """Git YOKSA: dosya sistemi (`.gitignore` saygisi YOK; `_ATIF_HARIC` adli dizinler, baglanti dizinleri budanir,
    okunamayan dizinler sayilir) -> (yollar, notlar): her budama BEYAN edilir."""
    cikti, bud, atlanan, okunmaz = [], set(), 0, []
    for r0, d0, f0 in os.walk(kok, onerror=lambda e: okunmaz.append(e.filename)):
        kalan = []
        for d in d0:
            if d in _ATIF_HARIC:
                bud.add(d)
            elif _adres_baglanti_mi(os.path.join(r0, d)):
                atlanan += 1
            else:
                kalan.append(d)
        d0[:] = kalan
        cikti += [_adres_yol_metni(_rel(os.path.join(r0, f), kok)) for f in f0]
    notlar = []
    if bud:
        notlar.append("budanan dizin adlari: %s" % ", ".join(sorted(bud)))
    if atlanan:
        notlar.append("baglanti (symlink/junction) dizini atlandi: %d" % atlanan)
    if okunmaz:
        notlar.append("okunamayan dizin: %d (ilk: %s)" % (len(okunmaz), _adres_yol_metni(_rel(sorted(okunmaz)[0], kok))))
    return sorted(cikti), notlar


def _adres_dosyalar(kok):
    """-> (kaynak: `git` | `git-alt` | `dosya`, yollar, notlar)."""
    if _adres_kok_git_mi(kok):
        return "git", _adres_git_dosyalari(kok), []
    if _adres_git_icinde(kok):
        return "git-alt", _adres_git_dosyalari(kok), []
    yollar, notlar = _adres_fs_dosyalari(kok)
    return "dosya", yollar, notlar


def _adres_atla_etiketi(yol):
    """Taranmayacak (gomulu/uretilmis) dosyanin etiketi (dizin adi ya da `*.sonek`); taranacaksa None. `yol` `/` ayiraclidir."""
    for parca in yol.split("/")[:-1]:
        if parca in _ADRES_ATLA_DIZIN:
            return parca
    for sonek in _ADRES_ATLA_SONEK:
        if yol.endswith(sonek):
            return "*" + sonek
    return None


def _adres_yol_ayir(yollar):
    """Yollar -> ({dil: [yol]}, {kapsam disi uzanti: adet}, {atlanan etiket: adet}). TEK suzgec yeri: atlama kapsam-disi sayimindan
    ONCE uygulanir; yalniz kod uzantili ya da kapsam disi uzantili dosyalar atlanan sayilir (README.md vb. hic sayilmaz)."""
    kod, disi, atla = dict((d, []) for d in _ADRES_DIL_SIRA), {}, {}
    for y in yollar:
        uz = os.path.splitext(y)[1].lower()
        if uz not in _ADRES_UZANTI and uz not in _ADRES_DISI_UZANTI:
            continue
        et = _adres_atla_etiketi(y)
        if et:
            atla[et] = atla.get(et, 0) + 1
        elif uz in _ADRES_UZANTI:
            kod[_ADRES_UZANTI[uz]].append(y)
        else:
            disi[uz] = disi.get(uz, 0) + 1
    return kod, disi, atla


def _adres_ham_oku(kok, yol, uygun=False):
    """-> (baytlar, None) ya da (None, sebep). sebep: `link` · `buyuk` · `okunamadi`. `uygun`: arayan lstat ile dosyanin duzenli,
    link olmayan ve tavan altinda oldugunu ZATEN dogruladi (ikinci stat atlanir)."""
    p = os.path.join(kok, *yol.split("/"))
    try:
        if not uygun:
            if os.path.islink(p):
                return None, "link"
            st = os.stat(p)
            if not stat.S_ISREG(st.st_mode):
                return None, "okunamadi"
            if st.st_size > _ADRES_DOSYA_TAVAN:
                return None, "buyuk"
        with open(p, "rb") as f:
            return f.read(), None
    except OSError:
        return None, "okunamadi"


def _adres_metne(ham):
    """Baytlar -> (normallestirilmis metin, uyari) ya da (None, `ikili`); uyari: None ya da `kodlama` (UTF-8 degil: latin-1)."""
    if b"\x00" in ham[:8192] and _adres_bom(ham) is None:
        return None, "ikili"
    metin, uyari = _adres_coz(ham)
    return _adres_duzle(metin), uyari


def _adres_oku(kok, yol):
    """-> (normallestirilmis metin, uyari) ya da (None, sebep). sebep: `link` · `buyuk` · `ikili` · `okunamadi`;
    uyari: None ya da `kodlama` (UTF-8 degil: latin-1 varsayildi)."""
    ham, sebep = _adres_ham_oku(kok, yol)
    return (None, sebep) if ham is None else _adres_metne(ham)


_ADRES_YUZDE = _ad_re(r"%(?=09|0A|0D|25)")


def _adres_alan(s):
    """Sutun degerinde sekme/satir sonu OLAMAZ: bu karakterler `%09` `%0A` `%0D` olur. Kacis TERSINIRDIR: kacis dizisine benzeyen
    gercek `%09`/`%0A`/`%0D`/`%25` once `%25..` olur (sekmeli ad ile `a%09b` adli dosya ayni anahtara DUSMEZ)."""
    return _ADRES_YUZDE.sub("%25", s).replace("\t", "%09").replace("\n", "%0A").replace("\r", "%0D")


def _adres_dosya_satiri(yol, metin):
    """`dosya` satiri: ad sutunu = dosyanin TAM SHA-256'si (normallestirilmis metin); bayatlik karari bunlara bakar."""
    ozet = _adres_sha(metin)
    return (_adres_alan(yol), "dosya", ozet, 1, metin.count("\n") + 1, ozet[:8])


def _adres_dosya_satirlari(yol, metin, dil):
    """Bir dosyanin defter satirlari: once `dosya` satiri, sonra tanimlar. Ayni (bas, bit) araligi bir kez hashlenir."""
    satirlar = metin.split("\n")
    n = len(satirlar)
    sat, onbellek = [_adres_dosya_satiri(yol, metin)], {}
    for tur, ad, bas, bit in _adres_cikar(_adres_cikarici_dili(yol, dil), metin):
        bas = min(max(bas, 1), n)
        bit = min(max(bit, bas), n)
        if (bas, bit) not in onbellek:
            onbellek[(bas, bit)] = _adres_iz(satirlar, bas, bit)
        sat.append((sat[0][0], tur, _adres_alan(ad), bas, bit, onbellek[(bas, bit)]))
    return sat


def _adres_cikarici_dili(yol, dil):
    """Dosyanin cikarici dil kodu: `.tsx/.jsx/.js` icin JSX maskeli `tsx`."""
    return "tsx" if dil == "ts" and os.path.splitext(yol)[1].lower() in _ADRES_JSX else dil


def _adres_dizinle(kok, kod):
    """{dil: [yol]} -> (satirlar, dosya sayilari, tanim sayilari, atlananlar {sebep: [yol]}, uyarilar {sebep: [yol]}).
    `sozdizimi` (dosyanin kendisi cikarilamaz) ARAC kusuru DEGILDIR; `cikarici` (beklenmeyen istisna) ARAC KUSURUDUR."""
    sat, dosya, tanim, atla, uyari = [], {}, {}, {}, {}
    for dil in _ADRES_DIL_SIRA:
        dosya[dil], tanim[dil] = 0, 0
        for yol in kod[dil]:
            metin, sebep = _adres_oku(kok, yol)
            if metin is None:
                atla.setdefault(sebep, []).append(yol)
                continue
            if sebep:
                uyari.setdefault(sebep, []).append(yol)
            try:
                s = _adres_dosya_satirlari(yol, metin, dil)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                s = [_adres_dosya_satiri(yol, metin)]
                atla.setdefault("sozdizimi", []).append(yol)
            except Exception:               # noqa: BLE001 — tek dosyanin cikarici kusuru tum defteri oldurmez, SAYILIR (exit 3)
                s = [_adres_dosya_satiri(yol, metin)]
                atla.setdefault("cikarici", []).append(yol)
            sat += s
            dosya[dil] += 1
            tanim[dil] += len(s) - 1
    return sat, dosya, tanim, atla, uyari


def _adres_ozet(dosya_satirlari):
    """Izlenen kod agacinin ozeti: (yol, dosya SHA-256) ciftlerinin SHA-256'sinin ilk 16 hex'i. Bayatlik karari BU."""
    govde = "\n".join("%s\t%s" % (r[0], r[2]) for r in dosya_satirlari)
    return _adres_sha(govde)[:16]


def _adres_disi_metni(disi):
    if not disi:
        return "-"
    return ",".join("%s:%d" % (u, n) for u, n in sorted(disi.items(), key=lambda x: (-x[1], x[0])))


def _adres_defter_metni(sat, kaynak, dosya, tanim, disi, atla, atlanan):
    sat.sort(key=lambda r: (r[0], r[3], -r[4], r[1], r[2]))
    dosya_sat = [r for r in sat if r[1] == "dosya"]
    dil = " ".join("%s=%d/%d" % (d, dosya[d], tanim[d]) for d in _ADRES_DIL_SIRA)
    baslik = ("# adres-defteri bicim=%s surum=%s kaynak=%s ozet=%s dosya=%d tanim=%d %s disi=%s atlandi=%d atlanan=%s"
              % (_ADRES_BICIM, SURUM, kaynak, _adres_ozet(dosya_sat), len(dosya_sat), len(sat) - len(dosya_sat), dil,
                 _adres_disi_metni(disi), sum(len(v) for v in atla.values()), _adres_disi_metni(atlanan)))
    if atla.get("cikarici"):
        baslik += " cikarici=%d" % len(atla["cikarici"])        # EKSIK defter damgasi (P5 K0): cikarici kusuru yoksa bicim BAYT-BAYT eski
    return "\n".join([baslik] + ["\t".join((r[0], r[1], r[2], str(r[3]), str(r[4]), r[5])) for r in sat]) + "\n"


def _adres_disi_satiri(disi, sinir=8):
    """`KAPSAM DISI DIL: n dosya (.kt 12, .java 3)` — bu dilimde cikarilmayan kaynak dilleri GIZLENMEZ."""
    sirali = sorted(disi.items(), key=lambda x: (-x[1], x[0]))
    ek = len(sirali) - sinir
    ad = ", ".join("%s %d" % (u, n) for u, n in sirali[:sinir]) + (", +%d diger" % ek if ek > 0 else "")
    return "KAPSAM DISI DIL: %d dosya (%s)" % (sum(disi.values()), ad)


def _adres_atlanan_satiri(atlanan):
    """`ATLANAN: n dosya (.yarn 1, node_modules 12, *.cjs 2)` — gomulu/uretilmis dosyalarin atlanmasi GIZLENMEZ (n azalan, sonra ad)."""
    sirali = sorted(atlanan.items(), key=lambda x: (-x[1], x[0]))
    return "ATLANAN: %d dosya (%s)" % (sum(atlanan.values()), ", ".join("%s %d" % (e, n) for e, n in sirali))


def _adres_sebep_satiri(baslik, sozluk):
    ad = ", ".join("%s %d" % (s, len(v)) for s, v in sorted(sozluk.items()))
    ilk = sorted(x for v in sozluk.values() for x in v)[:3]
    return "%s: %d dosya (%s); ilk: %s" % (baslik, sum(len(v) for v in sozluk.values()), ad, ", ".join(ilk))


_ADRES_KAYNAK_METNI = {"git": "git (izlenen dosyalar)", "git-alt": "git (alt dizin; izlenen dosyalar)",
                       "dosya": "dosya sistemi (git YOK; .gitignore saygisi YOK)"}


def _adres_kur(kok, y, p):
    """`adres --kur`: `arsiv/hafiza/ADRES.tsv`yi yeniden uretir (deterministik; ayni agac + ayni motor + ayni Python
    surumu -> bayt-bayt ayni). 0 kuruldu · 3 bir dosyada cikarici BEKLENMEDIK istisna firlatti (defter yine yazilir)."""
    kaynak, yollar, notlar = _adres_dosyalar(kok)
    kod, disi, atlanan = _adres_yol_ayir(yollar)
    sat, dosya, tanim, atla, uyari = _adres_dizinle(kok, kod)
    metin = _adres_defter_metni(sat, kaynak, dosya, tanim, disi, atla, atlanan)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
    except OSError as e:
        oldur("PROJE YAPISI bozuk: %s dizin olmali (%s)" % (_rel(os.path.dirname(p), kok), e), 2)
    korunan = _adres_eski_saglam(p) if atla.get("cikarici") else None     # K0a: cikarici kusuru SAGLAM defteri EZMEZ
    if korunan is None:
        yaz(p, metin)
        _adres_kur_ciktisi(kok, p, metin, (kaynak, notlar, dosya, tanim), (disi, atlanan, atla, uyari))
    else:
        print("ADRES DEFTERI KURULAMADI: %d dosyada cikarici istisnasi" % len(atla["cikarici"]))
        print("ESKI DEFTER KORUNDU: %s (%d bayt, tanim %s)" % (_rel(p, kok), korunan[0], korunan[1]))
        print("  " + _adres_sebep_satiri("ATLANDI", atla))
    if atla.get("cikarici"):
        print("  ARAC KUSURU: %d dosyada cikarici BEKLENMEDIK istisna firlatti (o dosyalarin tanimi YOK) - exit 3"
              % len(atla["cikarici"]))
        return 3
    return 0


def _adres_kur_ciktisi(kok, p, metin, kaynak_bilgisi, disi_bilgisi):
    """`--kur` konsolu (defter YAZILDI). Cikarici kusurlu EKSIK defterde ilk satir `EKSIK KURULDU` der (basari DEMEZ)."""
    kaynak, notlar, dosya, tanim = kaynak_bilgisi
    disi, atlanan, atla, uyari = disi_bilgisi
    print("ADRES DEFTERI %sKURULDU: %s (%d bayt)" % ("EKSIK " if atla.get("cikarici") else "", _rel(p, kok),
                                                      len(metin.encode("utf-8"))))
    print("  kaynak : %s" % _ADRES_KAYNAK_METNI[kaynak])
    for n in notlar:
        print("  not    : " + n)
    print("  dosya  : %d, tanim %d" % (sum(dosya.values()), sum(tanim.values())))
    print("  dil    : %s" % " ".join("%s %d/%d" % (d, dosya[d], tanim[d]) for d in _ADRES_DIL_SIRA))
    if disi:
        print("  " + _adres_disi_satiri(disi))
    if atlanan:
        print("  " + _adres_atlanan_satiri(atlanan))
    if atla:
        print("  " + _adres_sebep_satiri("ATLANDI", atla))
    if uyari:
        print("  " + _adres_sebep_satiri("UYARI (UTF-8 degil, latin-1 varsayildi)", uyari))
    print("  NOT: cagiranlar sozcuk eslesmesidir; C#/Dart/TS/JS cikarimi desen tabanlidir (AST kadar kesin DEGIL)")


def _adres_eksik_mi(baslik):
    """Defter basligi CIKARICI kaynakli atlama tasiyor mu (EKSIK defter; `sozdizimi`/`ikili` atlamasi eksik DEGILDIR)?"""
    return baslik.get("cikarici", "0") not in ("", "0")


def _adres_eski_saglam(p):
    """Mevcut defter OKUNABILIR, bicimi taninir ve cikarici kaynakli EKSIK degilse (bayt, tanim sayisi metni); aksi None
    (yok / okunamaz / bozuk / eksik: SAGLAM degil). Hicbir istisna ya da `oldur` yok."""
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as f:
            satirlar = f.read().split("\n")
        boyut = os.path.getsize(p)
    except OSError:
        return None
    durum, veri = _adres_defter_coz(satirlar)
    if durum != "tamam" or _adres_eksik_mi(veri[0]):
        return None
    return boyut, veri[0].get("tanim", "?")


# ---------------------------------------------------------------- defteri okuma + sorgu

def _adres_baslik_coz(satir):
    if not satir.startswith("# adres-defteri "):
        return None
    b = {}
    for t in satir[len("# adres-defteri "):].split(" "):
        k, ayrac, v = t.partition("=")
        if ayrac:
            b[k] = v
    return b


def _adres_defter_oku(p):
    """-> ('yok', None) · ('bozuk', sebep) · ('tamam', (baslik, tanimlar, {yol: (sha, satir)}))."""
    if not os.path.isfile(p):
        return "yok", None
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as f:
            satirlar = f.read().split("\n")
    except OSError as e:
        oldur("ADRES.tsv OKUNAMADI: %s" % e, 3)
    return _adres_defter_coz(satirlar)


def _adres_defter_coz(satirlar):
    """Defter satirlari -> ('bozuk', sebep) · ('tamam', (baslik, tanimlar, {yol: (sha, satir)})). Saf: disk/`oldur` YOK."""
    baslik = _adres_baslik_coz(satirlar[0].rstrip("\r"))
    if baslik is None or baslik.get("bicim") != _ADRES_BICIM:
        return "bozuk", "baslik taninmiyor (bicim=%s bekleniyor)" % _ADRES_BICIM
    tanim, dosya = [], {}
    for n, s in enumerate(satirlar[1:], 2):
        r = s.rstrip("\r").split("\t")
        if not s.rstrip("\r"):
            continue
        try:
            bas, bit = int(r[3]), int(r[4])
        except (ValueError, IndexError):
            return "bozuk", "%d. satir bozuk" % n
        if len(r) != 6 or not 1 <= bas <= bit:
            return "bozuk", "%d. satir bozuk" % n
        if r[1] == "dosya":
            dosya[r[0]] = (r[2], bit)
        else:
            tanim.append((r[0], r[1], r[2], bas, bit, r[5]))
    for r in tanim:
        if r[0] in dosya and r[4] > dosya[r[0]][1]:
            return "bozuk", "%s: tanim satiri dosya sonunu asiyor" % r[0]
    return "tamam", (baslik, tanim, dosya)


# ---------------------------------------------------------------- sorgu onbellegi (P2.1 KALEM 4): UCUZ bayatlik yolu
# Her sorgu butun agaci yeniden ozetlemesin diye {yol: (mtime_ns, boyut, ctime_ns, tam SHA-256)} PROJE DISINDA tutulur (`tempfile.gettempdir()`;
# anahtar = proje kokunun realpath SHA-256'sinin ilk 16 hex'i) — projeye dosya EKLENMEZ, ADRES.tsv ICERIGI/bicimi DEGISMEZ (mtime
# ortama ozgudur: deftere yazilamaz). Onbellek yalniz BIR NOTTUR: (mtime_ns, boyut, ctime_ns) ayniysa icerik ozetlenmez, degilse ya da girdi
# yoksa icerik okunur. DOGRULUK KURALLARI: (1) deftere BAGLI: onbellegin `ozet`i defter basligindakiyle ayni degilse HIC kullanilmaz
# (`--kur` defteri yenileyince eski onbellek kendiliginden duser); (2) RACY (git'in racy-git mantigi): mtime'i (POSIX'te ctime'i de) taramanin basladigi ana
# `_ADRES_ONB_PAY`'dan daha yakin (ya da ilerideki) dosya onbellege GIRMEZ — ayni boyut + korunmus mtime ile icerik degisikligi
# yeniden ozetlenir; (3) yok / bozuk / baska kullanicinin / yazilamayan onbellek = TAM yol (komutu DUSURMEZ, exit degismez);
# (4) POSIX'te anahtara ctime (degisiklik zamani) da girer: icerik yazmak da os.utime/touch -r ile mtime'i GERI almak da ctime'i
# ilerletir, yani "ayni boyut + eski mtime" degisikligi GORULUR; izin degisikligi (chmod/setfacl) de ctime'i ilerletir: okunamaz olan dosya yeniden okunmayi dener.
# (5) WINDOWS: stdlib stat'ta degisiklik zamani YOKTUR (st_ctime = olusturma zamani); ChangeTime dosya basina ctypes ile
# (kernel32 CreateFileW + GetFileInformationByHandleEx/FileBasicInfo) okunur — os.utime/robocopy /COPY:T de onu ilerletir. YALNIZ NTFS/ReFS
# birimlerinde (`_adres_nt_ntfs_mi`; FAT/exFAT'ta ChangeTime yazma zamanidir: anlamsiz). ctypes yuklenemez / birim NTFS degil / dosya acilamaz
# (uzun yol, paylasim ihlali) ise anahtar None: o dosya onbellege GIRMEZ, tam yol (KAPALI hata, yanlis negatif yok).
# BILINEN SINIR (beyanli): proje agacinin icinde BASKA birime baglanmis (mount/junction) dizin NTFS olmayabilir: orasi denetlenmez.
_ADRES_ONB_SURUM = 2
_ADRES_ONB_PAY = 3 * 10 ** 9              # ns (3 sn): FAT'in 2 sn mtime cozunurlugunu da kapsar
_ADRES_ONB_ATLA = "-"                     # sha yerine: dosya IKILI (cagiran taramasinda atlanir)


def _adres_onb_yolu(kok):
    """Onbellek dosyasinin yolu; gecici dizin yoksa ya da PROJE AGACININ ICINDEYSE (gettempdir hicbir aday dizine yazamazsa cwd'ye
    duser) None (onbellek KAPALI, tam yol: projeye dosya EKLENMEZ)."""
    try:
        dizin = tempfile.gettempdir()
    except OSError:
        return None
    gercek = os.path.normcase(os.path.realpath(kok))
    try:
        icinde = os.path.commonpath([os.path.normcase(os.path.realpath(dizin)), gercek]) == gercek
    except ValueError:
        icinde = False                        # farkli surucu: proje icinde olamaz
    if icinde:
        return None
    return os.path.join(dizin, "hafiza-adres-%s.json" % hashlib.sha256(os.fsencode(gercek)).hexdigest()[:16])


def _adres_onb_oku(yol, ozet):
    """-> {yol: (mtime_ns, boyut, ctime_ns, sha)}. Yok / bozuk (1e999 gibi tasan sayi dahil) / baska deftere (ozet) ait / BASKA
    kullanicinin dosyasi -> {} (tam yol)."""
    try:
        if hasattr(os, "getuid") and os.stat(yol).st_uid != os.getuid():
            return {}
        with open(yol, encoding="utf-8") as f:
            v = json.load(f)
        if v["surum"] != _ADRES_ONB_SURUM or v["ozet"] != ozet:
            return {}
        return dict((y, (int(g[0]), int(g[1]), int(g[2]), str(g[3]))) for y, g in v["dosyalar"].items())
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        return {}


def _adres_onb_yaz(yol, ozet, dosyalar):
    """Atomik yazar (gecici dosya + os.replace; yalniz sahibi okur). HER hata sessizdir: onbellek yazilamazsa komut DUSMEZ."""
    import time
    veri = json.dumps({"surum": _ADRES_ONB_SURUM, "ozet": ozet, "yazildi_ns": time.time_ns(), "dosyalar": dosyalar})
    gecici = "%s.%d.tmp" % (yol, os.getpid())
    try:
        fd = os.open(gecici, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(veri)
        os.replace(gecici, yol)
    except OSError:
        try:
            os.unlink(gecici)
        except OSError:
            return


_ADRES_NT: dict = {}                          # Windows: kernel32 baglari ve birim (NTFS/ReFS) hukmu; surec basina bir kez


def _adres_nt_baglar():
    """Windows: kernel32 baglari (ctypes) ya da None (yuklenemedi; Windows degil)."""
    if sys.platform != "win32":
        return None
    if "k" not in _ADRES_NT:
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            vp, u32, wp = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p
            k.CreateFileW.restype = vp
            k.CreateFileW.argtypes = [wp, u32, u32, vp, u32, u32, vp]
            k.GetFileInformationByHandleEx.argtypes = [vp, ctypes.c_int, vp, u32]
            k.CloseHandle.argtypes = [vp]
            k.GetVolumePathNameW.argtypes = [wp, wp, u32]
            k.GetVolumeInformationW.argtypes = [wp, vp, u32, vp, vp, vp, wp, u32]
        except (ImportError, AttributeError, OSError):
            k = None
        _ADRES_NT["k"] = k
    return _ADRES_NT["k"]


def _adres_nt_ntfs_mi(kok):
    """Proje kokunun birimi NTFS/ReFS mi (ChangeTime yalniz orada anlamli). Okunamazsa False (onbellek kapali: tam yol)."""
    k = _adres_nt_baglar()
    if k is None:
        return False
    if kok not in _ADRES_NT:
        import ctypes
        kokyol, ad, ok = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(64), False
        if k.GetVolumePathNameW(os.path.abspath(kok), kokyol, 1024):
            ok = bool(k.GetVolumeInformationW(kokyol.value, None, 0, None, None, None, ad, 64)) and ad.value.upper() in ("NTFS", "REFS")
        _ADRES_NT[kok] = ok
    return _ADRES_NT[kok]


def _adres_nt_degisim_ns(kok, p):
    """Windows: dosyanin ChangeTime'i (unix epoch ns) ya da None (NTFS/ReFS degil, acilamadi: onbellege GIRMEZ). Dosyayi ACMAZ (yalniz
    nitelik tutamaci: FILE_READ_ATTRIBUTES, paylasim tam, reparse noktasi izlenmez)."""
    if not _adres_nt_ntfs_mi(kok):
        return None
    import ctypes
    k = _adres_nt_baglar()
    p = os.path.abspath(p)
    if len(p) > 240 and not p.startswith("\\\\"):
        p = "\\\\?\\" + p
    h = k.CreateFileW(p, 0x80, 7, None, 3, 0x80 | 0x00200000, None)
    if h is None or h == ctypes.c_void_p(-1).value:
        return None
    try:
        b = (ctypes.c_int64 * 5)()               # FILE_BASIC_INFO: Creation, LastAccess, LastWrite, Change (100 ns, 1601) + nitelik
        if not k.GetFileInformationByHandleEx(h, 0, ctypes.byref(b), ctypes.sizeof(b)):
            return None
        return (b[3] - 116444736000000000) * 100
    finally:
        k.CloseHandle(h)


def _adres_onb_anahtar(kok, yol):
    """-> (mtime_ns, boyut, ctime_ns) ya da None (link / duzensiz / buyuk / okunamadi: onbellege GIRMEZ, tam yol). ctime_ns = DEGISIKLIK
    zamani (POSIX st_ctime; Windows ChangeTime, `_adres_nt_degisim_ns`: alinamazsa None)."""
    p = os.path.join(kok, *yol.split("/"))
    try:
        st = os.lstat(p)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > _ADRES_DOSYA_TAVAN:
        return None
    ct = _adres_nt_degisim_ns(kok, p) if os.name == "nt" else st.st_ctime_ns
    return None if ct is None else (st.st_mtime_ns, st.st_size, ct)


def _adres_onb_taze_mi(anahtar, t0):
    """RACY korumasi: mtime ya da ctime taramanin basladigi andan (t0) en az PAY once degilse girdi onbellege GIRMEZ (her zaman
    yeniden ozetlenir)."""
    return max(anahtar[0], anahtar[2]) < t0 - _ADRES_ONB_PAY


def _adres_ara(ham, metin, yol, dil, arama):
    """Bir dosyada adin cagri isabetleri -> (satirlar, maskeli gecis, maske kurulamadi). `metin` None ise ham baytlar ONCE suzulur:
    ad ASCII + BOM yok + ortada U+FEFF yok + ham baytlarda ad yoksa dosya metne CEVRILMEZ (UTF-16/32 BOM'lu ya da UTF-8 olmayan
    dosyada suzme KAPALI: metne cevrilir)."""
    if arama is None:
        return [], 0, 0
    if metin is None:
        if arama[2] is not None and arama[2] not in ham and _adres_bom(ham) is None and ham.find(b"\xef\xbb\xbf", 1) < 0:
            return [], 0, 0
        metin = _adres_metne(ham)[0]
    if metin is None or not arama[0].search(metin):
        return [], 0, 0
    return _adres_dosya_isabeti(metin, _adres_cikarici_dili(yol, dil), arama[1])


def _adres_dosya_tara(kok, yol, dil, arama, onb, t0):
    """Bir kod dosyasi -> (tam SHA-256 ya da None, cagiran satirlari, maskeli gecis, maske kurulamadi, onbellek girdisi ya da None).
    UCUZ YOL: (mtime_ns, boyut, ctime_ns) onbellektekiyle ayniysa icerik OZETLENMEZ; cagiran aramasi yoksa dosya HIC okunmaz."""
    anahtar = _adres_onb_anahtar(kok, yol)
    g = onb.get(yol)
    sha = g[3] if (anahtar is not None and g is not None and g[:3] == anahtar) else None
    if sha is not None and (arama is None or sha == _ADRES_ONB_ATLA):
        return (None if sha == _ADRES_ONB_ATLA else sha), [], 0, 0, g
    ham = _adres_ham_oku(kok, yol, anahtar is not None)[0]
    if ham is None:
        return None, [], 0, 0, None
    metin = None
    if sha is None:
        metin = _adres_metne(ham)[0]
        sha = _ADRES_ONB_ATLA if metin is None else _adres_sha(metin)
        g = (anahtar + (sha,)) if anahtar is not None and _adres_onb_taze_mi(anahtar, t0) else None
    if sha == _ADRES_ONB_ATLA:
        return None, [], 0, 0, g
    return (sha,) + _adres_ara(ham, metin, yol, dil, arama) + (g,)


def _adres_tara(kok, kod, arama, onb):
    """Izlenen kod dosyalarini BIR kez gezer -> ({yol: tam SHA-256}, {yol: [satir]}, [maskeli gecis, maske kurulamayan dosya],
    {yol: onbellek girdisi}); `arama` = (on suzme deseni, sozcuk deseni, ham bayt ipucu) ya da None. Maske YALNIZ ham metinde ad
    SOZCUK olarak gectiginde kurulur. `onb` = `_adres_onb_oku` sonucu ({} = onbellek yok: tam yol)."""
    import time
    bugun, isabet, notlar, yeni = {}, {}, [0, 0], {}
    t0 = time.time_ns()
    for dil in _ADRES_DIL_SIRA:
        for yol in kod[dil]:
            sha, sat, say, hata, g = _adres_dosya_tara(kok, yol, dil, arama, onb, t0)
            if g is not None:
                yeni[yol] = g
            if sha is None:
                continue
            bugun[_adres_alan(yol)] = sha
            notlar[0] += say
            notlar[1] += hata
            if sat:
                isabet[_adres_alan(yol)] = sat
    return bugun, isabet, notlar, yeni


def _adres_dosya_isabeti(metin, dil, desen):
    """Bir dosyada adin CAGRI isabetleri -> (satirlar, yorum/dize icinde kalip sayilmayan gecis sayisi, maske kurulamadi mi).
    Maske tanim cikaricisininkiyle AYNI fonksiyondur (`_ad_maske`; interpolasyon delikleri gercek kod). YALNIZ bilinen sinir
    (ic ice derinlik: RecursionError) ham metne duser ve SAYILIP bildirilir; baska her istisna ARAC KUSURUDUR (exit 3), yutulmaz."""
    ana, ac = _AD_DIL_AYAR[dil]
    try:
        maske = _ad_maske(metin, ana, ac, True)
    except RecursionError:
        return _adres_satir_isabetleri(metin, desen), 0, 1
    maskeli = sum(1 for m in desen.finditer(metin) if maske[m.start():m.end()] != m.group())      # ham metinde gecip maskede KOD olmayan
    return _adres_satir_isabetleri(metin, desen, maske), maskeli, 0


def _adres_satir_isabetleri(metin, desen, maske=None):
    """Sozcuk isabetlerinin satir numaralari (artan; AYNI satirdaki birden cok gecis TEK kez). Isabetler `maske`de (yoksa `metin`de)
    aranir; satir numarasi ORIJINAL metinden sayilir (maskede dize/yorum ici satir sonlari bosluk olur, uzunluk ayni)."""
    sat, son, say = [], 0, 1
    for m in desen.finditer(metin if maske is None else maske):
        say += metin.count("\n", son, m.start())
        son = m.start()
        if not sat or sat[-1] != say:
            sat.append(say)
    return sat


def _adres_bugun(kok, ozet, arama, yaz):
    """Izlenen kod agacinin BUGUNKU durumu — UCUZ bayatlik yolu: `adres` sorgusu (`yaz=True`) VE `kapi` H20 (`yaz=False`: kapi diske
    YAZMAZ, onbellek yalniz OKUNUR) AYNI fonksiyonu kullanir (ikinci bayatlik kodu yok). Defterin `ozet`ine bagli sorgu onbellegi okunur;
    `yaz` ise tarama sonrasi DEGISTIYSE yeniden yazilir (yazilamazsa sessiz: komut ve exit degismez)
    -> (bugun {yol: tam SHA-256}, isabet, notlar, defter BAYAT mi, kod {dil: [yol]}, kaynak `git`|`git-alt`|`dosya`)."""
    kaynak, yollar, _notlar = _adres_dosyalar(kok)
    kod = _adres_yol_ayir(yollar)[0]
    yol = _adres_onb_yolu(kok)
    onb = _adres_onb_oku(yol, ozet) if yol else {}
    bugun, isabet, notlar, yeni = _adres_tara(kok, kod, arama, onb)
    if yaz and yol and yeni != onb:
        _adres_onb_yaz(yol, ozet, yeni)
    bayat = _adres_ozet([(y, "dosya", s) for y, s in sorted(bugun.items())]) != ozet
    return bugun, isabet, notlar, bayat, kod, kaynak


def _adres_arama(ad):
    """(on suzme deseni, sozcuk deseni, ham bayt ipucu). On suzme `$ad`i (Dart ic ekleme) de yakalar; maske pahali oldugundan YALNIZ ad
    SOZCUK olarak gecen dosyalarda kurulur (alt metin eslesmesi yaygin adlarda cok daha fazla dosyada maske kurardi). Ipucu: ad ASCII
    ise bayt hali (ham baytlarda yoksa dosya metne cevrilmez; `_adres_ara`), degilse None."""
    return (re.compile(r"(?<!\w)%s(?![\w$])" % re.escape(ad)), re.compile(r"(?<![\w$])%s(?![\w$])" % re.escape(ad)),
            ad.encode("ascii") if ad.isascii() else None)


def _adres_bayat_sayisi(dosyalar, bugun):
    yollar = set(dosyalar) | set(bugun)
    return sum(1 for y in yollar if (dosyalar.get(y) or (None,))[0] != bugun.get(y))


def _adres_eslestir(tanimlar, ad):
    """-> ('tam', satirlar) · ('kismi', satirlar) · (None, [])."""
    tam = [r for r in tanimlar if r[2] == ad or r[2].endswith("." + ad)]
    if tam:
        return "tam", tam
    k = ad.lower()
    kismi = [r for r in tanimlar if k in r[2].lower()]
    return ("kismi", kismi) if kismi else (None, [])


def _adres_tanim_satiri(r):
    return "%s%s  L%d-%d  #%s  %s" % (r[0], _ADRES_AYRAC + _ADRES_AYRAC.join(r[2].split(".")), r[3], r[4], r[5], r[1])


def _adres_sahip(tanimlar, n):
    """Bir dosyanin satir -> o satiri kapsayan EN DAR tanim adi (yoksa None) haritasi (en buyuk aralik once, ic ice
    tanimlar sonra boyanir; esit aralikta daha derin nitelikli ad kazanir)."""
    sahip = [None] * (n + 2)
    for r in sorted(tanimlar, key=lambda r: (-(r[4] - r[3]), r[2].count("."), r[3])):
        bas, bit = r[3], min(r[4], n)
        if bit >= bas:
            sahip[bas:bit + 1] = [r[2]] * (bit - bas + 1)
    return sahip


def _adres_cagiranlar(tanimlar, isabet, ad):
    """Isabetleri CAGIRANIN adresine gruplar (tanim satirlari HARIC) -> [(yol, kapsayan ad ya da None, [satir])]."""
    dosya_tanim, tanim_satiri = {}, set()
    for r in tanimlar:
        dosya_tanim.setdefault(r[0], []).append(r)
        if r[2] == ad or r[2].endswith("." + ad):
            tanim_satiri.add((r[0], r[3]))
    grup = {}
    for yol in sorted(isabet):
        sahip = _adres_sahip(dosya_tanim.get(yol, ()), isabet[yol][-1])
        for satir in isabet[yol]:
            if (yol, satir) not in tanim_satiri:
                grup.setdefault((yol, sahip[satir]), []).append(satir)
    return [(y, k, s) for (y, k), s in sorted(grup.items(), key=lambda x: (x[0][0], x[1][0], x[0][1] or ""))]


def _adres_cagiran_satiri(g):
    """`yol > Sinif > uye:satir,satir` (en cok `_ADRES_SATIR_TAVAN` satir no + `,+N`)."""
    yol, ad, sat = g
    ek = ",+%d" % (len(sat) - _ADRES_SATIR_TAVAN) if len(sat) > _ADRES_SATIR_TAVAN else ""
    return "%s%s%s:%s%s" % (yol, _ADRES_AYRAC, _ADRES_AYRAC.join(ad.split(".")) if ad else "(dosya)",
                            ",".join(map(str, sat[:_ADRES_SATIR_TAVAN])), ek)


def _adres_yakin(tanimlar, ad):
    """En yakin adlar; aday tavani (uzunlugu sorguya en yakin `_ADRES_YAKIN_ADAY` ad) yuz binlerce adli defterde sureyi sinirlar."""
    son = ad.split(".")[-1]
    adaylar = sorted(set(r[2].split(".")[-1] for r in tanimlar), key=lambda c: (abs(len(c) - len(son)), c))
    import difflib
    return difflib.get_close_matches(son, adaylar[:_ADRES_YAKIN_ADAY], n=_ADRES_YAKIN_ADET, cutoff=0.3)


def _adres_sinirli(satirlar, tavan, bicim):
    """En cok `tavan` satir basar + `+N daha`."""
    for s in satirlar[:tavan]:
        print(bicim(s))
    if len(satirlar) > tavan:
        print("  +%d daha" % (len(satirlar) - tavan))


def _adres_benzer(tanimlar, ad, bul):
    """TAM eslesme VARKEN adi iceren DIGER adlar (`ShouldResync` -> `ShouldResyncAsync`): tanim adresleri (en cok 10 satir)."""
    son = ad.split(".")[-1]
    k, tam = son.lower(), set(r[2] for r in bul)
    ben = [r for r in tanimlar if r[2] not in tam and r[2].split(".")[-1] != son and k in r[2].split(".")[-1].lower()]
    if ben:
        print("BENZER AD (adi iceren; %d ad, %d tanim):" % (len(set(r[2].split(".")[-1] for r in ben)), len(ben)))
        _adres_sinirli(ben, _ADRES_BENZER_TAVAN, lambda r: "  " + _adres_tanim_satiri(r))


def _adres_maske_notlari(notlar):
    """Maskenin gizlenemez beyani: yorum/dize icinde kalip sayilmayan gecisler · maskesi kurulamayan (ham taranan) dosyalar."""
    if notlar[0]:
        print("NOT: %d yorum/metin icindeki gecis sayilmadi" % notlar[0])
    if notlar[1]:
        print("NOT: %d dosyada maske kurulamadi - ham metin tarandi (o dosyada yorum/metin icindeki gecisler de sayildi)" % notlar[1])


def _adres_ad_cevabi(tanimlar, isabet, ad, baslik, notlar=(0, 0)):
    """`adres <ad>` govdesi: tanimlar + cagiranlar. 0 bulundu · 1 bulunamadi."""
    kip, bul = _adres_eslestir(tanimlar, ad)
    if kip is None:
        print("BULUNAMADI: %s" % ad)
        yakin = _adres_yakin(tanimlar, ad)
        print("  en yakin ad: %s" % (", ".join(yakin) if yakin else "(yok)"))
        if baslik.get("disi", "-") != "-":
            print("  (defter kapsami disi: %s)" % baslik["disi"])
        if baslik.get("atlandi", "0") != "0":
            print("  (defterde ATLANDI: %s dosya - o dosyalardaki tanimlar yok)" % baslik["atlandi"])
        if baslik.get("atlanan", "-") != "-":
            print("  (defter TARAMADI - gomulu/uretilmis dosyalar atlandi: %s)" % baslik["atlanan"])
        return 1
    print("TANIM (%d%s):" % (len(bul), ", kismi eslesme" if kip == "kismi" else ""))
    _adres_sinirli(bul, _ADRES_TANIM_TAVAN, lambda r: "  " + _adres_tanim_satiri(r))
    adlar = sorted(set(r[2].split(".")[-1] for r in bul))
    if kip == "tam":
        _adres_benzer(tanimlar, ad, bul)
    if len(adlar) != 1:
        print("  %d farkli ad eslesti - cagiranlar icin TAM ad ver." % len(adlar))
        return 0
    grup = _adres_cagiranlar(tanimlar, isabet, adlar[0])
    print("CAGIRANLAR (%d adres):" % len(grup) if grup else "CAGIRANLAR: yok")
    _adres_sinirli(grup, _ADRES_CAGIRAN_TAVAN, lambda g: "  " + _adres_cagiran_satiri(g))
    _adres_maske_notlari(notlar)
    print("NOT: cagiranlar sozcuk eslesmesidir")
    return 0


def _adres_mahalle_cevabi(tanimlar, onek):
    """`adres --mahalle <onek>`: o onekteki tanimlarin tek satirlik listesi (en cok 60 satir). 0 bulundu · 1 bos."""
    onek = onek.replace("\\", "/")
    while onek.startswith("./"):
        onek = onek[2:]
    onek = "" if onek == "." else onek
    bul = [r for r in tanimlar if r[0].startswith(onek)]
    if not bul:
        print("BULUNAMADI: %s ile baslayan yolda tanim yok" % onek)
        return 1
    print("MAHALLE %s: %d tanim, %d dosya" % (onek, len(bul), len(set(r[0] for r in bul))))
    butce, gosterilen, son_yol = _ADRES_MAHALLE_TAVAN, 0, None
    for r in bul:
        yeni = r[0] != son_yol
        if butce < (2 if yeni else 1):
            break
        if yeni:
            print("  " + r[0])
            butce, son_yol = butce - 1, r[0]
        print("    %s %s L%d-%d" % (r[1], r[2], r[3], r[4]))
        butce, gosterilen = butce - 1, gosterilen + 1
    if gosterilen < len(bul):
        print("  +%d daha" % (len(bul) - gosterilen))
    return 0


def _adres_yaz_dene(p, metin):
    """Sorgu icindeki yeniden kurulusun yazimi: yazilamazsa (izin / salt-okunur / disk) komutu DUSURMEZ (`oldur` YOK) -> bool."""
    d = os.path.dirname(p) or "."
    if (os.path.lexists(p) and not os.access(p, os.W_OK)) or not os.access(d, os.W_OK | os.X_OK):
        return False
    try:
        _atomik_yaz(p, metin)
    except OSError:
        return False
    return True


def _adres_eksik_yeniden(kok, p, veri):
    """K0b: cikarici kusurlu EKSIK defter sorguda 'guncel' SAYILMAZ (`ozet` kaynak agacini yansittigi icin bayatlik yolu onu
    yakalamaz): once defter yeniden kurulmayi denenir. Yeni kurulus EKSIK degilse yazilir (yazilamazsa bellekte kullanilir) ve
    sorgu onunla cevaplanir; hala eksikse ESKI defter korunur ve durum BEYAN edilir. -> (durum, veri); sorgu exit'i degismez."""
    kaynak, yollar, _notlar = _adres_dosyalar(kok)
    kod, disi, atlanan = _adres_yol_ayir(yollar)
    sat, dosya, tanim, atla, _uyari = _adres_dizinle(kok, kod)
    if atla.get("cikarici"):
        print("ADRES DEFTERI EKSIK: %d dosyada cikarici istisnasi (yeniden kurma denendi: hala eksik) - hafiza.py adres --kur"
              % len(atla["cikarici"]))
        return "tamam", veri
    metin = _adres_defter_metni(sat, kaynak, dosya, tanim, disi, atla, atlanan)
    if _adres_yaz_dene(p, metin):
        print("ADRES DEFTERI YENIDEN KURULDU: eksik defter onarildi (%s)" % _rel(p, kok))
    else:
        print("ADRES DEFTERI YENIDEN KURULDU (BELLEKTE): defter yazilamadi, sorgu bellekteki defterle cevaplandi")
    return _adres_defter_coz(metin.split("\n"))


def _adres_sorgu(kok, p, a):
    durum, veri = _adres_defter_oku(p)
    if durum == "tamam" and _adres_eksik_mi(veri[0]):                  # K0b: EKSIK defter "guncel" SAYILMAZ
        durum, veri = _adres_eksik_yeniden(kok, p, veri)
    if durum != "tamam":
        print("ADRES DEFTERI %s - hafiza.py adres --kur" % ("YOK" if durum == "yok" else "BOZUK (%s)" % veri))
        return 1
    baslik, tanimlar, dosyalar = veri
    arama = None
    if a.ad is not None:
        bul = _adres_eslestir(tanimlar, a.ad)[1]
        adlar = sorted(set(r[2].split(".")[-1] for r in bul))
        arama = _adres_arama(adlar[0]) if len(adlar) == 1 else None
    bugun, isabet, notlar, bayat, _kod, _kaynak = _adres_bugun(kok, baslik.get("ozet"), arama, True)
    if bayat:
        print("ADRES DEFTERI BAYAT: %d dosya degisti - hafiza.py adres --kur" % _adres_bayat_sayisi(dosyalar, bugun))
    if a.ad is not None:
        kod_ = _adres_ad_cevabi(tanimlar, isabet, a.ad, baslik, notlar)
    else:
        kod_ = _adres_mahalle_cevabi(tanimlar, a.mahalle)
    return 1 if (bayat or kod_) else 0


def cmd_adres(a):
    """`adres`: kod adres defteri. Tam olarak BIRI: `<ad>` (tanim + cagiranlar) · `--kur` (defteri uret) · `--mahalle <onek>`.

    CIKIS KODLARI (yeni kod EKLENMEZ): 0 bulundu / kuruldu · 1 bulunamadi, defter YOK/BOZUK ya da BAYAT (cevap yine basilir) ·
    2 kullanim hatasi · 3 arac kusuru (git cagrisi basarisiz, defter okunamadi, cikarici beklenmedik istisna)."""
    kok = kok_bul(a.kok)
    if a.ad is not None:
        a.ad = a.ad.strip()
    if (bool(a.ad) + bool(a.kur) + (a.mahalle is not None)) != 1:
        oldur("adres: tam olarak BIRI gerekir: <ad> | --kur | --mahalle <onek>")
    rc = rc_oku(kok) if os.path.isfile(os.path.join(kok, RC_AD)) else dict(VARSAYILAN_RC)
    y = Y(kok, rc)
    p = os.path.join(y.h, _ADRES_DEFTER)
    yol_on_kontrol(y, dizinler=(y.h,), dosyalar=(p,), sessiz=True)
    return _adres_kur(kok, y, p) if a.kur else _adres_sorgu(kok, p, a)
# ==== ADRES DEFTERI (P2) SON ====


# ==== PARMAK IZLI ATIF (P5) BASLANGIC ====
# P5 (besli-paket/IS_EMRI_P5_PARMAK_IZLI_ATIF.md, TASARIM P5, Onur kilitleri 10 Eki 2026): kod adresi atiflarinin "kod
# degisti, defter eski kaldi" bayatligi gizlenemesin.
# K1: `not` aninda SATIR ICI DAMGA (govde parmak izi, `ad`#a3f9c1d2) · K2: `kapi` H20 (damgali atifta govde degisti mi) · K3: `not` aninda
# DOGUSTA BAYAT (son N commit'te degisti mi).
# KISIT (TASARIM §6-3): adres kodunu artik `adres` komutu VE bu blok cagirir; blogun HER istisnasi (`SystemExit` dahil) `OLCULEMEDI`ye
# cevrilir ve `not`/`kapi`nin diger hukumlerini ETKILEYEMEZ. `fail`/`F`/`O` kanallari, `oldur` cagrilari ve platform dallari
# (`os.name`/`sys.platform`) BILEREK YOK: bu blok yalniz uyari uretir. Yukleme aninda etkisiz: modul duzeyinde yalniz def + literal.
# Govde parmak izi `ADRES.tsv`yi ureten AYNI fonksiyondan gelir (`_adres_dosya_satirlari` -> `_adres_iz`): ikinci hash kodu YOK.
# Belirtec tanimi H18'in `_atif_cikar` kurallariyla AYNI (`_ATIF_BT`/`_ATIF_TANIM`/`_ATIF_YOL`): ikinci kopya yazilmaz. TEK fark (K5):
# dil sabitleri listesi (`_DAMGA_SABIT`) yalniz bu blokta uygulanir, H18'i ETKILEMEZ.
# P5.2 BIRLESIK DAMGA: bir AD 2.._BIRLESIK_TAVAN tanima cozulurse iz = sha256("\n".join(sorted(tek tek govde izleri)))[:8] (yol GIRMEZ);
# TEK tanimda iz o tanimin kendi izidir (K1 ile geri uyumlu); tavan asilirsa damga YOK (COKLU). H20 (P5.3) ve `not` K1/K3 (P5.4) bayat
# defterde BELLEKTE tazelenmis AYNI kumeyi kullanir (`_h20_taze`; ikinci bayatlik/cikarim yolu YOK).
# Bilinen sinirlar: ANLAM olculmez (yalniz "dayandigi kod degisti" soylenir) · ad -> dosya eslemesi ADRES.tsv'den gelir (defter
# bayatsa taze kume BELLEKTE cikarilir (H20 P5.3, `not` K1/K3 P5.4; aday belirtec yoksa `not` defteri aynen kullanir);
# satir -> sembol eslemesi (`yol:N`) dosyanin CANLI cikarimindan yapilir) · yol:N
# damgasi N. satiri kapsayan EN DAR tanimindir · birlesik izde HANGI tanimin degistigi soylenmez · sinif + kurucu ayni kumeye girer.

_DAMGA_HEX = _ad_re(r"#[0-9a-f]{8}(?![0-9A-Za-z_])")
_DAMGA_KELIME = _ad_re(r"[0-9A-Za-z_]")
_DAMGA_SABIT = frozenset(("true", "false", "null", "None", "True", "False", "nil", "this", "self", "void", "undefined"))
_DAMGA_YUZDE = _ad_re(r"%(09|0A|0D|25)")
_DAMGA_ADET_TAVAN = 10                    # `ATIF DAMGALANDI` satirinda en cok bu kadar belirtec + `+N daha`
_BIRLESIK_TAVAN = 5                       # bir ad en cok bu kadar tanima cozulurse BIRLESIK iz uretilir (6+: COKLU, damga YOK)
_BIRLESIK_EK = {1: "i", 2: "si", 3: "u", 4: "u", 5: "i"}      # `3 tanimdan 3'u`: ASCII Turkce sayi eki


def _damga_jetonlar(satir):
    """Bir satirdaki backtick'li belirtecler -> [(kapanis backtick'inin SONU, metin, tur `ad`|`yol`, damga `#xxxxxxxx` ya da None,
    damgalanabilir mi)]. Damga eklenecek konum = kapanis backtick'inin hemen sonu. Cift/uclu backtick araliklari (``x``) ATLANIR
    (damga backtick kosusunu boler). Kapanis backtick'ine bitisik sozcuk karakteri (apostrofsuz ek) varsa belirtec taninir ama
    DAMGALANAMAZ: yeni damga sonekle birlesip bir sonraki `not`ta damga olarak taninmaz (idempotans bozulur). DIL SABITLERI
    (`_DAMGA_SABIT`: true false null None True False nil this self void undefined; tam eslesme, buyuk/kucuk harf AYNEN) DAMGASIZ
    belirtec olarak aday SAYILMAZ (K5): `ATIF COZULEMEDI: true` gurultusu, damga ve H20 DAMGASIZ sayimi yok. DAMGALI olan (`None`#hex)
    okunur: damga acik bir isarettir, gizlenemez. H18 (`_atif_cikar`) bu listeden ETKILENMEZ."""
    cikti = []
    for m in _ATIF_BT.finditer(satir):
        once = satir[m.start() - 1] if m.start() > 0 else ""
        sonra = satir[m.end()] if m.end() < len(satir) else ""
        if once == "`" or sonra == "`":
            continue
        t = m.group(1).strip()
        tur = "yol" if _ATIF_YOL.fullmatch(t) else ("ad" if _ATIF_TANIM.fullmatch(t) else None)
        if tur:
            d = _DAMGA_HEX.match(satir, m.end())
            if tur == "ad" and t in _DAMGA_SABIT and d is None:
                continue
            cikti.append((m.end(), t, tur, d.group() if d else None, d is not None or not _DAMGA_KELIME.match(sonra)))
    return cikti


def _damga_cit_ici(L):
    """Her satir icin: kod citi (``` / ~~~) ICINDE mi (cit satirlari dahil)? `kod_disi` ile AYNI `_cit` durum makinesi."""
    ic, acik = [], None
    for s in L:
        m = _cit(s)
        if m is not None:
            if acik is None:
                acik = (m[0], m[1])
            elif m[0] == acik[0] and m[1] >= acik[1] and not m[2].strip():
                acik = None
            ic.append(True)
        else:
            ic.append(acik is not None)
    return ic


def _damga_defter(y):
    """-> ('tamam', (taban {taban ad: [yol]}, ad {kisa ad: [(yol, tam ad)]}, tam kapsam mi, defter `ozet`i, {yol: (sha, bit)},
    bilinmez dosyalar (), defter `kaynak`i)) ya da ('yok'|'bozuk'|'eksik'|'okunamadi', sebep). `tam kapsam`: defterde ATLANDI dosya yok
    (yoksa bir sembolun YOKLUGU kanitlanamaz). `ozet` + dosya shalari + kaynak H20'nin bayatlik olcumu icindir (`_h20_taze`; bilinmez =
    o olcumun cikarilamayan dosyalari). `oldur` YOK (sessiz): arac kusuru da OLCULEMEDI sebebidir."""
    p = os.path.join(y.h, _ADRES_DEFTER)
    if os.path.islink(p) or not duzenli_dosya(p):
        return "yok", "adres defteri YOK - hafiza.py adres --kur"
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as f:
            satirlar = f.read().split("\n")
    except OSError:
        return "okunamadi", "adres defteri OKUNAMADI"
    durum, veri = _adres_defter_coz(satirlar)
    if durum != "tamam":
        return "bozuk", "adres defteri BOZUK (%s)" % veri
    if _adres_eksik_mi(veri[0]):
        return "eksik", "adres defteri EKSIK (cikarici kusuru) - hafiza.py adres --kur"
    taban, ad = {}, {}
    for yol in veri[2]:
        taban.setdefault(yol.rsplit("/", 1)[-1], []).append(yol)
    for yol, _tur, tam, _bas, _bit, _iz in veri[1]:
        ad.setdefault(tam.rsplit(".", 1)[-1], []).append((yol, tam))
    return "tamam", (taban, ad, veri[0].get("atlandi", "0") in ("", "0"), veri[0].get("ozet"), veri[2], (), veri[0].get("kaynak"))


def _damga_ham_satirlar(yol, ham, dil):
    """Dosya BAYTLARI -> ([(tam ad, bas, bit, iz)], None) ya da (None, sebep). Defteri ureten fonksiyonlar: `_adres_metne` (kodlama +
    satir sonu normallestirme) + `_adres_dosya_satirlari` -> ayni govde, ayni parmak izi (calisma agaci VE git surumleri icin TEK yol)."""
    metin = _adres_metne(ham)[0]
    if metin is None:
        return None, "IKILI"
    try:
        satirlar = _adres_dosya_satirlari(yol, metin, dil)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None, "SOZDIZIMI"
    except Exception:  # noqa: BLE001 - cikarici kusuru: OLCULEMEDI (CIKARICI); `not`/`kapi` dusmez
        return None, "CIKARICI"
    return [(r[2], r[3], r[4], r[5]) for r in satirlar if r[1] != "dosya"], None


def _damga_yol_ac(yol):
    """Defter yolu (sutun kacisi `%09 %0A %0D %25`) -> gercek yol (canli cikarim VE K3 git okumasi AYNI cozumu kullanir)."""
    return _DAMGA_YUZDE.sub(lambda m: {"09": "\t", "0A": "\n", "0D": "\r", "25": "%"}[m.group(1)], yol)


def _damga_dosya_satirlari(kok, yol):
    """Dosyanin CANLI cikarimi (bellekte; diske YAZILMAZ) -> ([(tam ad, bas, bit, iz)], None) ya da (None, sebep). `yol` defterden
    gelir (sutun kacisi cozulur; kok disina kacan yol reddedilir)."""
    yol = _damga_yol_ac(yol)
    if yol.startswith("/") or ".." in yol.split("/"):
        return None, "YOL_GECERSIZ"
    dil = _ADRES_UZANTI.get(os.path.splitext(yol)[1].lower())
    if dil is None:
        return None, "DIL_YOK"
    if not os.path.lexists(os.path.join(kok, *yol.split("/"))):
        return None, "DOSYA_YOK"
    ham, sebep = _adres_ham_oku(kok, yol)
    if ham is None:
        return None, sebep.upper()
    return _damga_ham_satirlar(yol, ham, dil)


def _damga_satirlar(kok, yol, onbellek):
    """`_damga_dosya_satirlari` + cagri basina dosya onbellegi."""
    if yol not in onbellek:
        onbellek[yol] = _damga_dosya_satirlari(kok, yol)
    return onbellek[yol]


def _damga_izler(kok, yol, onbellek):
    """-> ({tam ad: [iz]}, None) ya da (None, sebep): dosyanin CANLI sembol izleri."""
    satirlar, sebep = _damga_satirlar(kok, yol, onbellek)
    if satirlar is None:
        return None, sebep
    izler = {}
    for tam, _bas, _bit, iz in satirlar:
        izler.setdefault(tam, []).append(iz)
    return izler, None


def _birlesik_iz(izler):
    """Tanimlarin govde izleri -> damga izi (BIRLESIK DAMGA, P5.2): TEK tanimda o tanimin KENDI izi (K1 damgalariyla geri uyumlu);
    2.._BIRLESIK_TAVAN tanimda SIRALI izlerin SHA-256'sinin ilk 8 hex'i. Yol GIRMEZ: dosya adi/yeri degisince iz DEGISMEZ."""
    return izler[0] if len(izler) == 1 else _adres_sha("\n".join(sorted(izler)))[:8]


def _ad_cozum(kok, adaylar, onbellek):
    """ADAY cift kumesi [(yol, tam)] (tekil, sirali) -> ('tamam', CANLI govde izleri [yol, sonra tam sirasiyla; asiri yuk = ayni tam
    icin birden cok iz]) · ('olculemedi', sebep) · ('yok', dosya yok muydu). `olculemedi`: bir aday dosyanin cikarimi arizali (arac
    kusuru) YA DA adaylardan BIR KISMI canli cikarimda yok (`DEFTER_BAYAT`: tasinmis/silinmis tanim — defter eskimis; eksik
    kumeden dogru bir birlesik iz ya da `GOVDE DEGISTI` cikmaz, `adres --kur` sonrasi cikar). `yok`: HIC aday kalmadi."""
    izler, hata, kayip, dosya_yok = [], None, 0, False
    for yol in sorted({y for y, _t in adaylar}):
        d, sebep = _damga_izler(kok, yol, onbellek)
        hata = hata or (sebep if d is None and sebep != "DOSYA_YOK" else None)
        dosya_yok = dosya_yok or (d is None and sebep == "DOSYA_YOK")
        for tam in sorted({t for y, t in adaylar if y == yol}):
            a = d.get(tam, []) if d is not None else []
            izler += a
            kayip += not a
    if hata:
        return "olculemedi", hata
    if kayip >= len(adaylar):
        return "yok", dosya_yok
    return ("olculemedi", "DEFTER_BAYAT") if kayip else ("tamam", izler)


def _damga_coz(kok, indeks, onbellek, metin, tur):
    """Belirtec -> ('tek', yol, tam ad) [`yol:N`] · ('birlesik', ((yol, tam ad), ...), None) [ad: 1.._BIRLESIK_TAVAN defter satiri] ·
    ('coklu', n, None) · ('yok', None, None) · ('olculemedi', sebep, None).
    Ad: defterde `tam ad` ya da `Tur.uye` SON EKI (ad -> dosya eslemesi defterden); defter satiri sayisi tavani asarsa COKLU. `yol:N`:
    dosya sonek eslesmesiyle (`_atif_coz`) TEK dosyaya cozulur; satir -> tanim eslemesi dosyanin CANLI cikarimindan yapilir (bayat
    defterin eski satir araliklari yanlis sembole damga basmasin); N..M araligini KAPSAYAN EN DAR tanim secilir (ic ice tanimlarda
    sinif degil uye); esit en dar birden cok tanim COKLU; ters aralik (M<N) COZULEMEZ."""
    taban, ad = indeks[0], indeks[1]
    if tur == "ad":
        a = ad.get(metin, [])
        if not a:
            return "yok", None, None
        return ("birlesik", tuple(sorted(set(a))), None) if len(a) <= _BIRLESIK_TAVAN else ("coklu", len(a), None)
    m = _ATIF_YOL.fullmatch(metin)
    bas = int(m.group(2))
    son = int(m.group(3) or bas)
    dosya = _atif_coz(taban, m.group(1))
    if son < bas or len(dosya) != 1:
        return ("coklu", len(dosya), None) if len(dosya) > 1 else ("yok", None, None)
    satirlar, sebep = _damga_satirlar(kok, dosya[0], onbellek)
    if satirlar is None:
        return "olculemedi", sebep, None
    kap = [(e - b, tam) for tam, b, e, _iz in satirlar if b <= bas and son <= e]
    if not kap:
        return "yok", None, None
    en_dar = min(k[0] for k in kap)
    dar = [tam for uz, tam in kap if uz == en_dar]
    return ("tek", dosya[0], dar[0]) if len(dar) == 1 else ("coklu", len(dar), None)


def _damga_karar(kok, cozum, onbellek):
    """Bir belirtecin COZUMU (`_damga_coz`) icin tek karar -> ('damga', iz, k) [k = tanim sayisi; k>=2: BIRLESIK iz] · ('coklu', n, 0) ·
    ('yok', None, 0) · ('olculemedi', sebep, 0). `yol:N`: TEK tanimin kendi izi (ayni tam icin asiri yuk COKLU). Ad: defter
    satirlarinin CANLI tum tanimlari (1.._BIRLESIK_TAVAN) tek birlesik iz olur; hicbir aday kusurlu olamaz."""
    d, yol, tam = cozum
    if d == "tek":
        izler, sebep = _damga_izler(kok, yol, onbellek)
        if izler is None:
            return "olculemedi", sebep, 0
        a = izler.get(tam, [])
        return ("damga", a[0], 1) if len(a) == 1 else (("coklu", len(a), 0) if a else ("yok", None, 0))
    if d != "birlesik":
        return d, yol, 0
    sonuc, v = _ad_cozum(kok, list(yol), onbellek)
    if sonuc == "olculemedi":
        return "olculemedi", v, 0
    if sonuc == "yok":
        return ("olculemedi", "DOSYA_YOK", 0) if v else ("yok", None, 0)
    return ("damga", _birlesik_iz(v), len(v)) if len(v) <= _BIRLESIK_TAVAN else ("coklu", len(v), 0)


def _damga_notu(metin, tur, karar):
    d, v, _k = karar
    if d == "coklu":
        return ("ATIF COKLU: %s (%d tanim, tavan %d) - damgalanmadi" % (metin, v, _BIRLESIK_TAVAN) if tur == "ad"
                else "ATIF COKLU: %s (%d tanim) - damgalanmadi" % (metin, v))
    if d == "yok":
        return "ATIF COZULEMEDI: %s" % metin
    return "ATIF OLCULEMEDI: %s (%s)" % (metin, v)


def _damga_ekle(L, jetonlar, karar):
    """Karari `damga` olan, damgalanabilir ve damgasiz belirteclere `#iz` ekler (sagdan sola: onceki konumlar kaymaz)."""
    for i, (son, m, t, _d, olur) in reversed([(i, j) for i, j in jetonlar if j[3] is None]):
        if olur and karar[(m, t)][0] == "damga":
            L[i] = L[i][:son] + "#" + karar[(m, t)][1] + L[i][son:]


def _damga_notlari(aday, sonekli, karar, tam=True):
    """K1 konsol satirlari: `ATIF DAMGALANDI` (en basta; birlesik iz ` [k tanim]` tasir; defter ATLANDI dosya tasiyorsa ve bir AD
    damgalandiysa hemen arkasina `ATIF NOT`: ad icin tanim kumesi EKSIK olabilir) + her damgalanamayan icin
    COKLU/COZULEMEDI/OLCULEMEDI."""
    notlar = [_damga_notu(m, t, karar[(m, t)]) for m, t in aday if karar[(m, t)][0] != "damga"]
    notlar += ["ATIF OLCULEMEDI: %s (bitisik sonek - damgalanmadi)" % m for m in sonekli]
    damgali = ["%s#%s%s" % (m, karar[(m, t)][1], " [%d tanim]" % karar[(m, t)][2] if karar[(m, t)][2] > 1 else "")
               for m, t in aday if karar[(m, t)][0] == "damga"]
    if damgali:
        fazla = len(damgali) - _DAMGA_ADET_TAVAN
        notlar.insert(0, "ATIF DAMGALANDI: %d (%s%s)" % (len(damgali), ", ".join(damgali[:_DAMGA_ADET_TAVAN]),
                                                        ", +%d daha" % fazla if fazla > 0 else ""))
        if not tam and any(t == "ad" and karar[(m, t)][0] == "damga" for m, t in aday):
            notlar.insert(1, "ATIF NOT: defter ATLANDI dosya iceriyor - ad icin tanim kumesi EKSIK olabilir (adres --kur: ATLANDI satirlari)")
    return notlar


def _damga_taze_yok(aday, sonekli, durum, sebep):
    """P5.4: H20'nin taze kumesi cikarilamadi (`_h20_taze`: tavan / olcum arizasi / evren farki / cikarici kusuru) -> EKSIK kumeden damga ve
    dogusta-bayat hukmu ASLA verilmez: her aday `ATIF OLCULEMEDI: <ad> (DEFTER_BAYAT)`, K3 tek `OLCULEMEDI` satiri, sebep `ATIF NOT`ta."""
    notlar = ["ATIF OLCULEMEDI: %s (DEFTER_BAYAT)" % m for m, _t in aday]
    notlar += ["ATIF OLCULEMEDI: %s (bitisik sonek - damgalanmadi)" % m for m in sonekli]
    notlar.append("ATIF NOT: taze aday kumesi cikarilamadi (%s: %s) - eksik kumeden damga/dogusta bayat VERILMEZ; hafiza.py adres --kur"
                  % (durum, sebep))
    notlar.append("DOGUSTA BAYAT: OLCULEMEDI (DEFTER_BAYAT: taze aday kumesi cikarilamadi)")
    return notlar


def _damga_bilinmez(kok, indeks, karar, onbellek):
    """P5.4: taze kumede cikarilamayan (BILINMEZ) dosya adi SOZCUK olarak iceriyorsa o adin kumesi EKSIK olabilir: damga YOK (`OLCULEMEDI
    (DEFTER_BAYAT)`; K3 de hukum vermez). Adi icermeyen dosya hukmu DEGISTIRMEZ (H20'nin `_h20_gizli`si: ikinci kod yolu yok)."""
    if indeks[5]:
        for (m, t), k in list(karar.items()):
            if t == "ad" and k[0] in ("damga", "yok") and _h20_gizli(kok, indeks, m, onbellek):
                karar[(m, t)] = ("olculemedi", "DEFTER_BAYAT", 0)


def _damga_uygula_ic(kok, y, govde):
    L = govde.split("\n")
    ic = _damga_cit_ici(L)
    jetonlar = [(i, j) for i, s in enumerate(L) if not ic[i] for j in _damga_jetonlar(s)]
    tum = sorted({(j[1], j[2]) for _i, j in jetonlar})
    aday = sorted({(j[1], j[2]) for _i, j in jetonlar if j[3] is None and j[4]})
    sonekli = sorted({j[1] for _i, j in jetonlar if j[3] is None and not j[4]})
    if not tum:
        return govde, []
    durum, indeks = _damga_defter(y)
    if durum != "tamam":
        return govde, (["ATIF OLCULEMEDI: " + indeks] if aday or sonekli else [])
    onbellek = {}
    if aday:        # P5.4: taze kume yalniz damgasiz ADAY belirtec VARKEN (aday yoksa `not` bayt-bayt ve sure olarak eski)
        durum, indeks = _h20_taze(kok, indeks, onbellek)   # bayat defterde H20'nin BELLEKTEKI taze kumesi (ikinci yol YOK)
        if durum != "tamam":
            return govde, _damga_taze_yok(aday, sonekli, durum, indeks)
    cozum = dict(((m, t), _damga_coz(kok, indeks, onbellek, m, t)) for m, t in tum)
    karar = dict(((m, t), _damga_karar(kok, cozum[(m, t)], onbellek)) for m, t in tum)
    if aday:
        _damga_bilinmez(kok, indeks, karar, onbellek)
    _damga_ekle(L, jetonlar, karar)
    sembol, coklu, bayat = _dogus_girdi(cozum, karar)
    return "\n".join(L), _damga_notlari(aday, sonekli, karar, indeks[2]) + _dogus_guvenli(kok, sembol, onbellek, coklu, bayat)


def _damga_uygula(kok, y, govde):
    """`not` fragman metnindeki backtick'li belirteclere satir ici parmak izi damgasi ekler -> (yeni govde, konsol satirlari).
    Aday belirtec yoksa (govde, []) — cikti BAYT-BAYT eski. Hicbir istisna disari sizmaz: `not`un yazma/exit yolu ETKILENMEZ."""
    try:
        return _damga_uygula_ic(kok, y, govde)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - KISIT 6-3: damga/dogus adimi `not`u DUSUREMEZ (OLCULEMEDI)
        return govde, ["ATIF OLCULEMEDI: %s" % type(e).__name__]


# ---------------------------------------------------------------- H20 GOVDE DEGISTI (P5 KALEM 2)
# `kapi`: canli defterdeki DAMGALI atiflari (`ad`#a3f9c1d2 · `yol:N`#a3f9c1d2) okur (H18 gibi yalniz `canli`). Ad -> dosya `ADRES.tsv`den;
# GUNCEL govde parmak izi o dosyanin CANLI cikarimindan (bellekte, diske YAZMADAN): bayat/ezilmis defter hukmu BOZMAZ; defter BAYATSA
# aday kumesi de bellekte tazelenir (P5.3, asagida). UYARIDIR: yalniz
# N kanalina yazar — `fail`/`O` YOK, cikis kodu DEGISMEZ (`--siki` dahil). Blogun her istisnasi `OLCULEMEDI`dir. Damgasiz ama cozulebilir
# belirtecler (damga uretilebilen: 1.._BIRLESIK_TAVAN tanim) DAMGASIZ, damgalanamayanlar (6+ tanim, iki dosya, asiri yuk) COKLU, cozulurken
# arac kusuru olanlar damgasiz-OLCULEMEDI olarak SAYILIR (gizlenemez; geriye donuk damgalama KAPSAM DISI).
_H20_LISTE_TAVAN = 20


def _h20_jetonlar(L):
    """Canli satirlari -> [(madde no | None, satir no, metin, tur, damga)]; kod citi icindeki satirlar HARIC. DAMGALI belirtec HER
    satirda aranir (damga acik bir isarettir: gizlenemez); madde no H18'in kuraliyla (`_atif_maddeler`, HAM satirlar: H18 ile ayni
    madde sinirlari; madde disinda None)."""
    ic = _damga_cit_ici(L)
    madde = {}
    for no, _sat, ix in _atif_maddeler(L):
        madde.update((i, no) for i in ix)
    return [(madde.get(i), i + 1, m, t, d) for i, s in enumerate(L) if not ic[i] for (_son, m, t, d, _o) in _damga_jetonlar(s)]


def _h20_yol(kok, indeks, onbellek, metin, damga):
    """Damgali `yol:N` -> ('ayni', None) · ('degisti', (yeni iz, 1, False)) · ('yok', None) · ('olculemedi', sebep). Damga dosyadaki HERHANGI bir
    tanimin canli izine esitse govde AYNI (satir kaymasi/tasinma degistirmez); degilse N. satiri kapsayan en dar tanimin izi."""
    m = _ATIF_YOL.fullmatch(metin)
    bas = int(m.group(2))
    son = int(m.group(3) or bas)
    dosya = _atif_coz(indeks[0], m.group(1))
    if len(dosya) != 1:
        return ("olculemedi", "DOSYA_COK") if dosya else ("yok", None)
    satirlar, sebep = _damga_satirlar(kok, dosya[0], onbellek)
    if satirlar is None:
        return ("yok", None) if sebep == "DOSYA_YOK" else ("olculemedi", sebep)
    if any(iz == damga[1:] for _t, _b, _e, iz in satirlar):
        return "ayni", None
    kap = sorted((e - b, iz) for _t, b, e, iz in satirlar if b <= bas and son <= e)
    return ("degisti", (kap[0][1], 1, False)) if kap and son >= bas else ("yok", None)


def _h20_hukum(kok, indeks, onbellek, metin, tur, damga):
    """Damgali belirtec -> ('ayni', None) · ('degisti', (yeni iz, tanim sayisi, damgali govde duruyor mu)) · ('yok', None) ·
    ('olculemedi', sebep). Ad: kapi
    aninda defter satirlarinin BUGUNKU (canli) tum tanimlarinin birlesik izi damgaya esit mi (tanim eklenmesi/silinmesi de izi
    degistirir); bugun 6+ tanim OLCULEMEDI [COKLU_TAVAN]."""
    if tur == "yol":
        return _h20_yol(kok, indeks, onbellek, metin, damga)
    satirlar_ = indeks[1].get(metin, [])
    if len(satirlar_) > _BIRLESIK_TAVAN:
        return "olculemedi", "COKLU_TAVAN"
    sonuc, v = _ad_cozum(kok, sorted(set(satirlar_)), onbellek)
    if sonuc != "tamam":
        return ("olculemedi", v) if sonuc == "olculemedi" else ("yok", None)
    if len(v) > _BIRLESIK_TAVAN:
        return "olculemedi", "COKLU_TAVAN"
    iz = _birlesik_iz(v)
    if iz == damga[1:]:
        return "ayni", None
    return "degisti", (iz, len(v), len(v) > 1 and damga[1:] in v)


def _h20_sinif(kok, indeks, onbellek, m, t):
    """DAMGASIZ belirtecin sinifi = `not`ta BASILAN K1 hukmu (`_damga_karar`: tek karar, ikinci kopya yok) -> ('damgasiz', None)
    [damga uretilebilir] · ('coklu', None) · ('olculemedi', sebep) [cozum SIRASINDA arac kusuru ya da kisman kayip: damgasiz ama
    OLCULEMEDI] · (None, None) [cozulemedi: kod adresi degil, SAYILMAZ]."""
    d, v, _k = _damga_karar(kok, _damga_coz(kok, indeks, onbellek, m, t), onbellek)
    return {"damga": "damgasiz", "coklu": "coklu", "olculemedi": "olculemedi"}.get(d), v if d == "olculemedi" else None


# P5.3 (KALEM 7): BAYAT defterde YENI tanim H20'den KACMASIN. Damgali adin aday kumesi defterden gelir; defterde OLMAYAN (yeni dosyada eklenen
# ya da ayni dosyada belirmis YENI tam adli) ayni adli tanim kumeye girmez, birlesik iz AYNI kalir ve hukum "0 degisti, 0 olculemedi" (SESSIZ
# TEMIZ) olurdu. H20 (damgali atif VARKEN) once `adres` sorgusunun AYNI ucuz bayatlik yoluyla (`_adres_bugun`; stat onbellegi yalniz OKUNUR,
# kapi hicbir sey YAZMAZ) defterin guncel olup olmadigini olcer. SECIM (a): defter bayatsa YALNIZ degisen/yeni dosyalar bellekte yeniden
# cikarilir (izlenen ama okunamayan / izlenmeyen silinenler ayrica ele alinir) -> TAZE aday kumesi, hukum defter tazeligine BAGLI DEGIL
# ((b) tek basina olmaz: ozet agactaki HER kod degisikligiyle bayatlar, P5'in cekirdek vakasi tam da bayat defterle kosar). Maliyet
# tavani (dosya sayisi + toplam bayt), olcum arizasi ya da cikarici KUSURU olursa SECIM (b): kesin POZITIFLER (`GOVDE DEGISTI`) korunur,
# `ayni`/`SEMBOL YOK` `OLCULEMEDI [DEFTER_BAYAT|DEFTER_BAYATLIK|DEFTER_EKSIK]` olur. Cikarilamayan YENI/degisen dosya (sozdizimi, ikili,
# buyuk, link) `tam kapsam`i bozar, satirlari `--kur` gibi DUSER ve adi sozcuk olarak ICEREN dosyada `ayni` `OLCULEMEDI [DEFTER_ATLANDI]`
# olur. Defter ATLANDI dosya tasirken yeni okunamayan dosya AYIRT EDILEMEZ (sayi tutmaz): hukum DEGISMEZ (P5.2 sinirinin aynisi).
# `not` K1/K3 (P5.4) AYNI taze kumeyi yalniz damgasiz ADAY belirtec VARKEN cikarir; DAMGASIZ/COKLU sayimlari her zaman defter indeksindendir.
_H20_TAZE_TAVAN = 100                     # bayat defterde bellekte yeniden cikarilacak EN COK dosya
_H20_TAZE_BAYT = 8 * 1024 * 1024          # ... ve bu dosyalarin toplam boyutu (deterministik maliyet siniri)


def _h20_boyut(kok, yol):
    try:
        return os.lstat(os.path.join(kok, *_damga_yol_ac(yol).split("/"))).st_size
    except OSError:
        return 0


def _h20_cikar(kok, indeks, degisen, izlenen, bugun, onbellek):
    """Degisen/yeni dosyalar + izlenen ama bugun OKUNAMAYANLAR canli cikarilir -> (taze {yol: satirlar}, bilinmez [yol]) ya da (None,
    sebep) [cikarici KUSURU]. `DOSYA_YOK` = tanimsiz dosya (satirlar bos); baska ariza (sozdizimi, ikili, buyuk, link) = tanimlari BILINMEZ.
    Defterde OLMAYAN izlenen-okunamayan dosya YALNIZ defter TAM kapsamliyken (atlandi=0) YENI sayilir: aksi halde `--kur`da da atlanmisti
    (surekli okunamayan dosya her bayat kosuyu gurultulemez)."""
    taze, bilinmez = {}, []
    for y in degisen + sorted(y for y in izlenen if y not in bugun):
        satirlar, sebep = _damga_satirlar(kok, y, onbellek)
        if satirlar is not None:
            taze[y] = satirlar
        elif sebep == "CIKARICI":
            return None, sebep
        elif sebep == "DOSYA_YOK":
            taze[y] = []
        elif y in indeks[4] or y in degisen or indeks[2]:
            bilinmez.append(y)
    return taze, bilinmez


def _h20_yeni_indeks(kok, indeks, bugun, kod, onbellek):
    """Bayat defter -> ('tamam', BELLEKTE taze indeks) · ('kusur', sebep) [cikarici kusuru] · ('bayat', sebep) [tavan]. Defterde sha'si
    FARKLI/OLMAYAN dosyalar canli cikarilir; izlenmeyen silinenler (git rm --cached, atlanan dizin, buyuk/kucuk harf adi) ve cikarilamayan
    dosyalar `--kur`un da gormeyecegi dosyalardir: satirlari dusulur. Degismeyen dosyalarin defter satirlari AYNEN kalir (icerik ozeti ayni
    => cikarim ayni). Satir basina BIR giris (asiri yuk ayri sayilir). Izlenen ama DISKTEN silinen dosya `--kur`da ATLANDI sayilir; burada
    tanimsiz dosyadir (`SEMBOL YOK` verilir: P5.2 `_v_dosyayok` ile pinli, bayat durum bu sinifta `--kur`dan daha cesurdur)."""
    eski = indeks[4]
    degisen = sorted(y for y, s in bugun.items() if (eski.get(y) or (None,))[0] != s)
    if len(degisen) > _H20_TAZE_TAVAN or sum(_h20_boyut(kok, y) for y in degisen) > _H20_TAZE_BAYT:
        return "bayat", "%d dosya degisti" % len(degisen)
    izlenen = set(_adres_alan(y) for ys in kod.values() for y in ys)
    taze, bilinmez = _h20_cikar(kok, indeks, degisen, izlenen, bugun, onbellek)
    if taze is None:
        return "kusur", bilinmez
    birak = set(taze) | set(bilinmez) | (set(eski) - set(bugun) - izlenen)
    ad = dict((k, [(y, t) for y, t in v if y not in birak]) for k, v in indeks[1].items())
    for y, satirlar in taze.items():
        for t, _b, _e, _iz in satirlar:
            ad.setdefault(t.rsplit(".", 1)[-1], []).append((y, t))
    taban = {}
    for y in sorted(bugun):
        taban.setdefault(y.rsplit("/", 1)[-1], []).append(y)
    return "tamam", (taban, ad, indeks[2] and not bilinmez, indeks[3], indeks[4], tuple(bilinmez), indeks[6])


def _h20_bugun(kok, ozet):
    """`_adres_bugun(yaz=False)`; `oldur`un stderr satiri ve `SON_HATA`si disari SIZMAZ (P5 blogunun `oldur` yan etkisi yok: hata istisna
    olarak doner, H20 onu OLCULEMEDI yapar)."""
    import contextlib
    import io
    son = SON_HATA[0]
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return _adres_bugun(kok, ozet, None, False)
    finally:
        SON_HATA[0] = son


def _h20_taze(kok, indeks, onbellek):
    """H20 ve `not` (K1 damga + K3 dogusta bayat, P5.4: TEK yol) icin TAZE indeks -> ('tamam', indeks) [defter guncel: AYNEN; bayat:
    bellekte yenilenmis] · ('kusur', sebep) [cikarici kusuru] · ('bayat', sebep) [tavan asildi] · ('bayatlik', sebep) [olcum arizasi,
    defter kaynagi uyusmuyor: SystemExit dahil HER istisna]."""
    try:
        bugun, _i, _n, bayat, kod, kaynak = _h20_bugun(kok, indeks[3])
        if not bayat:
            return "tamam", indeks
        if kaynak.startswith("git") != str(indeks[6]).startswith("git"):     # evren (git ls-files / dosya sistemi) defterinkinden farkli
            return "bayatlik", "KAYNAK"
        return _h20_yeni_indeks(kok, indeks, bugun, kod, onbellek)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - KISIT 6-3: bayatlik olcumu istisnasi OLCULEMEDI'dir
        return "bayatlik", type(e).__name__


def _h20_gizli(kok, indeks, ad, onbellek):
    """Cikarilamayan (BILINMEZ) dosyalardan biri `ad`i SOZCUK olarak iceriyor mu? Okunamayan/ikili/buyuk dosya iceriyor SAYILIR (kapali
    hata). Dosya metni cagri basina BIR kez okunur (`onbellek`, ("metin", yol) anahtari)."""
    desen = _adres_arama(ad)[1]
    for y in indeks[5]:
        if ("metin", y) not in onbellek:
            ham = _adres_ham_oku(kok, _damga_yol_ac(y))[0]
            onbellek[("metin", y)] = _adres_metne(ham)[0] if ham is not None else None
        metin = onbellek[("metin", y)]
        if metin is None or desen.search(metin):
            return True
    return False


def _h20_say(kok, indeks, hukum, jetonlar, onbellek):
    """-> (degisen [(yer, metin, eski damga, (yeni iz, k, kume notu))], yok [(yer, metin, damga)], olc {sebep: n} [DAMGALI atif], olu
    {sebep: n} [damgasiz belirtec: arac kusuru], damgasiz sayisi, coklu sayisi). `yer` = `md.N` (madde icinde) ya da `satir N`.
    DAMGASIZ/COKLU/damgasiz-OLCULEMEDI yalniz MADDE icindeki (H18'in atif maddesi) belirteclerdir: defter tamamken her COZULEBILIR aday
    belirtec TAM BIR sinifa duser (damgali · COKLU · DAMGASIZ · damgasiz-OLCULEMEDI); arac kusuru sinif toplamini AZALTMAZ, yalniz
    saglamken `yok` olanlar kadar ARTIRABILIR (kusur `yok` hukmunu veremez). SEMBOL YOK yalniz defter TAM kapsamliyken (ATLANDI dosya
    yok) hukumdur; aksi halde OLCULEMEDI (eksik kapsam sembolu gizlemis olabilir)."""
    degisen, yok, olc, olu, z, c = [], [], {}, {}, 0, 0
    for no, satir, m, t, d in jetonlar:
        if d is None:
            sinif, v = _h20_sinif(kok, indeks, onbellek, m, t) if no is not None else (None, None)
            z += sinif == "damgasiz"
            c += sinif == "coklu"
            if sinif == "olculemedi":
                olu[v] = olu.get(v, 0) + 1
            continue
        yer = "md.%d" % no if no is not None else "satir %d" % satir
        h, v = _h20_hukum(kok, hukum, onbellek, m, t, d)
        if h == "yok" and not hukum[2]:
            h, v = "olculemedi", "DEFTER_ATLANDI"
        if h == "ayni" and t == "ad" and hukum[5] and _h20_gizli(kok, hukum, m, onbellek):
            h, v = "olculemedi", "DEFTER_ATLANDI"
        if h == "degisti":
            degisen.append((yer, m, d, v))
        elif h == "yok":
            yok.append((yer, m, d))
        elif h == "olculemedi":
            olc[v] = olc.get(v, 0) + 1
    return degisen, yok, olc, olu, z, c


def _h20_satirlari(a, degisen, yok, olc, olu, z, c):
    """H20 ozeti + ayrinti satirlari (en cok `_H20_LISTE_TAVAN`; HEPSI sayilir). Bos H20 (atif yok, damgasiz/coklu yok) -> [].
    OLCULEMEDI alani damgali + damgasiz olculemeyenlerin toplamidir; damgasiz olculemeyen VARSA ayrim `(damgali X, damgasiz Y)` ile
    GORUNUR (yoksa hepsi damgalidir: eski cikti BAYT-BAYT)."""
    if not a and not z and not c and not olu:
        return []
    tum = dict(olc)
    for k_, v_ in olu.items():
        tum[k_] = tum.get(k_, 0) + v_
    ayrim = " (damgali %d, damgasiz %d)" % (sum(olc.values()), sum(olu.values())) if olu else ""
    sebep = " [%s]" % ", ".join("%s:%d" % (k, v) for k, v in sorted(tum.items())) if tum else ""
    cikti = ["H20: %d atif | %d GOVDE DEGISTI | %d SEMBOL YOK | %d OLCULEMEDI%s%s | %d COKLU | %d DAMGASIZ"
             % (a, len(degisen), len(yok), sum(tum.values()), ayrim, sebep, c, z)]
    ayrinti = ["H20: %s `%s`%s %s -> #%s%s IDDIA KODDAN ESKI OLABILIR" % (
        yer, m, " [%d tanim]" % yeni[1] if yeni[1] > 1 else "", d, yeni[0],
        " TANIM SAYISI DEGISTI (damgali govde duruyor) -" if yeni[2] else "") for yer, m, d, yeni in degisen]
    ayrinti += ["H20: %s `%s` %s SEMBOL YOK - IDDIA KODDAN ESKI OLABILIR" % (yer, m, d) for yer, m, d in yok]
    cikti += ayrinti[:_H20_LISTE_TAVAN]
    if len(ayrinti) > _H20_LISTE_TAVAN:
        cikti.append("H20: ... +%d daha (ekranda kirpildi, HEPSI sayildi)" % (len(ayrinti) - _H20_LISTE_TAVAN))
    return cikti


def _h20_hesapla(kok, y):
    """H20 N satirlari ([] = sessiz). Canlida aday belirtec yoksa; ya da defter yok/bozuk/eksikken damgali atif da yoksa SESSIZ
    (damgasiz projelerde `kapi` ciktisi BAYT-BAYT eski)."""
    jetonlar = _h20_jetonlar(satirlar(y.canli))
    if not jetonlar:
        return []
    a = sum(1 for j in jetonlar if j[4] is not None)
    durum, indeks = _damga_defter(y)
    onbellek, hukum = {}, indeks
    if durum == "tamam" and a:                      # damgali atif VARKEN defter bayatligi olculur (DAMGASIZ/COKLU sayimi defterden)
        durum, hukum = _h20_taze(kok, indeks, onbellek)
    if durum in ("bayat", "bayatlik", "kusur"):     # taze kume cikarilamadi: kesin pozitifler KORUNUR, `ayni`/`yok` OLCULEMEDI olur
        etiket = "DEFTER_EKSIK" if durum == "kusur" else "DEFTER_" + durum.upper()
        degisen, yok, olc, olu, z, c = _h20_say(kok, indeks, indeks, jetonlar, onbellek)
        kalan = a - len(degisen) - sum(olc.values())
        if kalan:
            olc[etiket] = olc.get(etiket, 0) + kalan
        return _h20_satirlari(a, degisen, [], olc, olu, z, c)
    if durum != "tamam":
        return _h20_satirlari(a, [], [], {"DEFTER_" + durum.upper(): a} if a else {}, {}, 0, 0)
    return _h20_satirlari(a, *_h20_say(kok, indeks, hukum, jetonlar, onbellek))


def _kapi_h20(N, kok, y):
    """H20 GOVDE DEGISTI (besli-paket/IS_EMRI_P5_PARMAK_IZLI_ATIF.md, KALEM 2). UYARI: yalniz N; `fail`/`O` YOK. Hicbir istisna
    (`SystemExit` dahil) `kapi`nin diger hukumlerini ETKILEYEMEZ: `OLCULEMEDI` olarak basilir (TASARIM §6-3)."""
    try:
        N.extend(_h20_hesapla(kok, y))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - KISIT 6-3: H20 istisnasi OLCULEMEDI'dir
        N.append("H20: OLCULEMEDI (%s)" % type(e).__name__)


def _h21_nerede(N, kok):
    """H21 SESSIZLIK (besli-paket/IS_EMRI_H21_SESSIZLIK.md, 20 Eki 2026): olcum YAPILABILIR mi? -> (olculur, ust_depo_koku | None). Olculemiyorsa
    OLCULEMEDI satirini KENDISI basar (hicbir dalda sessiz YOK): git calistirilamiyor · depo degil · git sorusu yanitsiz. Alt dizin ('KOK_DEGIL')
    OLCULUR: `check-attr`/`ls-files` kok'e GORELI yollarla calisir ve ust deponun `.gitattributes`ini de hesaba katar (secim gerekcesi: DURUM O29)."""
    if not shutil.which("git"):
        iz = ".git var" if os.path.lexists(os.path.join(kok, ".git")) else ("ust dizinde .git var" if _ust_git_izi(kok) else ".git yok")
        N.append("H21: OLCULEMEDI (git calistirilamiyor, %s) — satir sonu korumasi olculemedi" % iz)
        return False, None
    if _git_kokte_mi(kok):
        return True, None
    hal, ayr = _git_hali(kok)
    if hal == "KOK_DEGIL":
        return True, ayr
    if hal == "TUTARSIZ":
        return True, None
    if hal == "DEPO_DEGIL":
        N.append("H21: OLCULEMEDI (git deposu degil) — satir sonu korumasi olculemedi")
        return False, None
    N.append("H21: OLCULEMEDI (git deposu OKUNAMADI: %s) — satir sonu korumasi olculemedi" % ayr)
    return False, None


def _h21_yoksayilan(kok, adaylar):
    """`.gitignore`a takilan izlenmeyen yollar klona GIRMEZ (satir sonu cevrimi onlari bozamaz): -> kume. `check-ignore` hata verirse bos kume
    (uyari AZALTILMAZ: sessiz PASS yok)."""
    if not adaylar:
        return set()
    try:
        r = _adres_git(kok, "check-ignore", "-z", "--stdin", timeout=30, input=("\0".join(adaylar) + "\0").encode("utf-8"))
    except (OSError, subprocess.SubprocessError):
        return set()
    if r.returncode not in (0, 1):
        return set()
    return set(x.decode("utf-8", "replace") for x in r.stdout.split(b"\0") if x)


def _h21_commitsiz_dizin(kok, top):
    """Koruma kaynagi `.gitattributes` COMMIT'li mi? `kok`tekinden baslar; alt dizin kipinde (`top` = ust deponun koku) ust depoya kadar her dizindeki
    `.gitattributes`e bakar (`check-attr` calisma agacindaki HERHANGI birini sayar; klon yalniz COMMIT'liyi tasir). -> ilk commit'siz dizin | None."""
    d = os.path.realpath(kok)
    n = lambda p: os.path.normcase(os.path.realpath(p))
    while True:
        if _ga_commitsiz(d):
            return d
        ust = os.path.dirname(d)
        if not top or n(d) == n(top) or ust == d:
            return None
        d = ust


def _h21_olc(kok, y):
    """`check-attr` olcumu -> (deger, izlenen, var, yok) | (None, sebep, None, None). `var`: diskte VAR (izlenen ya da izlenmeyen) ve `.gitignore`da
    OLMAYAN muhurlu yollar (klona girenler); `yok`: `.gitignore`dakiler (klona girmez)."""
    yollar = _ga_muhur_yollari(y)
    deger, izlenen, sebep = _ga_check_attr(kok, yollar)
    if deger is None:
        return None, sebep, None, None
    var = [p for p in yollar if p in izlenen or os.path.lexists(os.path.join(kok, p))]
    yok = _h21_yoksayilan(kok, [p for p in var if p not in izlenen])
    return deger, izlenen, [p for p in var if p not in yok], yok


def _h21_satir(kok, top, deger, izlenen, var, yok):
    """Olcumden H21 satiri -> metin | None (korumali kok depoda VE korumali alt dizinde sessiz; alt dizinde yalniz `klona girecek muhurlu yol YOK` bilgisi basar)."""
    nerede = (" (alt dizin: ust depo %s)" % top) if top else ""
    acik = [p for p in var if deger.get(p, "unspecified") != "unset"]
    cdizin = _h21_commitsiz_dizin(kok, top) if (izlenen and not acik) else None
    if acik:
        iz = len([p for p in var if p in izlenen])
        return ("H21: satir sonu cevrimi muhurlu dosyayi bozabilir%s — muhurlu %d yol (izlenen %d, izlenmeyen %d); %d'inde `text` unset DEGIL (%s=%s). "
                "`hafiza.py kur` (blok YOKSA %s blogunu yazar; blok eskiyse once sil) ya da elle `-text`"
                % (nerede, len(var), iz, len(var) - iz, len(acik), acik[0], deger.get(acik[0], "unspecified"), _GA_AD))
    if cdizin:
        ad = _GA_AD if os.path.normcase(os.path.realpath(cdizin)) == os.path.normcase(os.path.realpath(kok)) else os.path.join(cdizin, _GA_AD).replace("\\", "/")
        return ("H21: %s commit'lenmemis (izlenmiyor ya da HEAD'den farkli) — `-text` korumasi KLONDA GORUNMEZ; `git add %s` ve commit "
                "(.gitignore'daysa `git add -f`)" % (ad, ad))
    if top and not var:
        ign = (" · %d yol .gitignore'da (klona girmez)" % len(yok)) if yok else ""
        return "H21: alt dizin (ust depo %s) — klona girecek muhurlu yol YOK%s" % (top, ign)
    return None   # korumali (kok ya da alt dizin): SESSIZ (23 Eki 2026 Onur kilidi: alt dizindeki bilgi satiri gurultuydu)


def _kapi_h21(N, kok, y):
    """H21 SATIR SONU MUHRU (besli-paket/IS_EMRI_GITATTRIBUTES_MUHUR.md KALEM 2, Onur kilidi 18 Eki 23:31; H21 SESSIZLIK 20 Eki). UYARI: yalniz N;
    `fail`/`O` YOK, cikis kodu DEGISMEZ (H18/H19 kalibi; mevcut Linux/macOS projelerini kirmiziya bogmamak icin). Muhurlu kumeden DISKTE VAR olan
    (izlenen ya da izlenmeyen; `.gitignore`dakiler HARIC: klona girmezler) bir yol icin `git check-attr text` `unset` DEGILSE: satir sonu cevrimi
    (core.autocrlf) o dosyayi ikinci klonda bozabilir; satir izlenen/izlenmeyen sayisini AYRI verir (izlenme sarti YOK: koruma yoklugu ilk
    commit'e kadar gizlenmez). Koruma calisma agacinda GORUNUYOR ama `.gitattributes` (projenin ya da, alt dizinde, ust deponun) izlenmiyor/HEAD'den
    farkliysa (klon yalniz COMMIT'li dosyayi tasir) ayri satir. Hicbir dalda SESSIZ DEGIL: depo degil / git calistirilamiyor / git yanitsiz / sorgu
    basarisiz => OLCULEMEDI (sessiz PASS yok); alt dizin OLCULUR: korumasizsa UYARI, korumaliysa (kokle ayni) SESSIZ — koruma kaynagi `.git/info/attributes`/`core.attributesFile` ise kokteki gibi gorunmez."""
    olculur, top = _h21_nerede(N, kok)
    if not olculur:
        return
    deger, izlenen, var, yok = _h21_olc(kok, y)
    if deger is None:
        N.append("H21: OLCULEMEDI (%s) — satir sonu korumasi olculemedi" % izlenen)
        return
    satir = _h21_satir(kok, top, deger, izlenen, var, yok)
    if satir:
        N.append(satir)


def _kapi_h22(N, kok, y):
    """H22 KARAR CAKISMASI (besli-paket/IS_EMRI_TERSINE_DONUS.md KALEM 2, Onur kilidi 8 Ara 2026). UYARI: yalniz N; `fail`/`O` YOK, cikis kodu DEGISMEZ
    (H18-H21 kalibi). Ayni konuda >1 GECERLI karar (kararlar/ + karar dizini) icin `H22: CAKISMA ADAYI ...`; konu alani olmayan GECERLI karar varsa
    `H22: CAKISMA OLCULEMEDI ...` (sessizlik yok). Blogun `karar-kaynagi` satirlariyla AYNI olcum (`_karar_cakismalari`). Yeni numara secildi (H11
    alt-bolmesi DEGIL): H11 karar BUTUNLUGU kapisidir, bolme mutantlari ve altin kume o parcaya baglidir; H22 ONA DOKUNMADAN eklenir."""
    kd = _karar_dizini_rc(rc_oku(kok))
    for satir in _karar_cakisma_satirlari(*_karar_cakismalari(y, kd)):
        N.append("H22: " + satir)


def _kapi_uyarilar(N, kok, y):
    """`_kapi_govde`nin TEK uyari cagrisi (TASARIM §6-2: govde 80 satir tavaninda): H18 (+ icinde H19) · H20 · H21 · H22. Yalniz N kanali."""
    _kapi_h18(N, kok, y)
    _kapi_h20(N, kok, y)
    try:
        _kapi_h21(N, kok, y)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - H21 istisnasi OLCULEMEDI'dir; diger hukumleri ETKILEYEMEZ (H20 kalibi)
        N.append("H21: OLCULEMEDI (%s)" % type(e).__name__)
    try:
        _kapi_h22(N, kok, y)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - H22 istisnasi OLCULEMEDI'dir (H21 kalibi)
        N.append("H22: OLCULEMEDI (%s)" % type(e).__name__)


# ---------------------------------------------------------------- DOGUSTA BAYAT (P5 KALEM 3)
# `not` aninda, K1'de TEK (`yol:N`) ya da BIRLESIK (ad: 1..5 tanim) COZULEN her sembol icin: sembolun dosyalarinin son N commit'teki
# surumleri (TEK `git cat-file --batch-check` + `--batch`, yollar stdin'den — H14 dersi; kok alt dizinse `--show-prefix`) AYNI
# cikaricidan gecirilir. En yakin degisim: HEAD'den geriye ilk k icin (0 <= k < N) sembolun govdesi `c_k` ile `c_(k+1)` surumlerinde
# FARKLIYSA "k commit once degisti" (o degisikligi GETIREN commit `c_k`); birlesikte `<k> tanimdan <x>'u` (HER tanim taranir). Calisma agaci HEAD'den farkliysa `commit'lenmemis degisiklik`. git yok / depo degil / sig gecmis -> OLCULEMEDI.
# ENGELLEMEZ: yalniz konsol satiri; `not` exit'i DEGISMEZ. N motorda SABIT (README'de beyanli). Tarih first-parent'tir. Git cagrilari
# terminal istemsiz + zaman asimli; toplam sure butcesi asilirsa kalan dosyalar OLCULEMEDI diye beyan edilir (`not` kilidi TUTARKEN calisir).
_DOGUS_N = 5                  # son N commit: HEAD + onceki N-1 (o pencerede govdesi degisen sembol uyarilir)
_DOGUS_DOSYA_TAVAN = 20       # bir `not`ta git gecmisi en cok bu kadar DOSYA icin sorulur (ustu OLCULEMEDI diye beyan edilir)
_DOGUS_ZAMAN_ASIMI = 20       # sn: tek git cagrisi
_DOGUS_BUTCE = 15             # sn: bir `not`ta dogusta bayat taramasinin toplam suresi


def _dogus_git(kok, *args, **kw):
    """`_adres_git` + zaman asimi (`OLCULEMEDI`ye `_dogus_guvenli`de cevrilir) + stdin KAPALI; `girdi=` verilirse stdin o baytlar
    (`cat-file --batch`: yollar komut satirina DIZILMEZ, H14 dersi)."""
    girdi = kw.get("girdi")
    if girdi is None:
        return _adres_git(kok, *args, timeout=_DOGUS_ZAMAN_ASIMI, stdin=subprocess.DEVNULL)
    return _adres_git(kok, *args, timeout=_DOGUS_ZAMAN_ASIMI, input=girdi)


def _dogus_gecmis(kok):
    """-> (HEAD'den geriye [sha] (first-parent, en cok N+1), None) ya da (None, sebep): git yok / depo degil / sig gecmis."""
    if not shutil.which("git"):
        return None, "git yok"
    r = _dogus_git(kok, "rev-parse", "--is-inside-work-tree")
    if r.returncode != 0 or r.stdout.strip() != b"true":
        hata = (r.stderr or b"").decode("utf-8", "replace")
        return None, "git deposu OKUNAMADI (dubious ownership)" if ("dubious ownership" in hata or "safe.directory" in hata) \
            else "git deposu degil"
    r = _dogus_git(kok, "rev-list", "--first-parent", "-n", str(_DOGUS_N + 1), "HEAD", "--")
    shalar = r.stdout.decode("ascii", "replace").split() if r.returncode == 0 else []
    if not shalar:
        return None, "commit yok"
    if len(shalar) <= _DOGUS_N:
        s = _dogus_git(kok, "rev-parse", "--is-shallow-repository")
        if s.returncode == 0 and s.stdout.strip() == b"true":
            return None, "sig gecmis: %d commit" % len(shalar)
    return shalar, None


def _dogus_cat_ayikla(ham, n, icerik):
    """`git cat-file --batch` (icerik=True) / `--batch-check` (False) ciktisi -> n kayit: ('blob', oid, boyut, bayt | None) · ('YOK',)
    [`<ad> missing`] · ('diger',) [tree/commit/ambiguous] · None (hizalanamayan/bozuk: kalanlar da None). Bicim: `<oid> <tur> <boyut>`
    [+ `\\n<icerik>` --batch'te, blob-DISI turde de ATLANIR] | `<ad> missing`."""
    kayit, pos = [], 0
    for _ in range(n):
        j = ham.find(b"\n", pos)
        parca = ham[pos:j].split(b" ") if j >= 0 else []
        pos = j + 1
        if parca and parca[-1] in (b"missing", b"ambiguous"):
            kayit.append(("YOK",) if parca[-1] == b"missing" else ("diger",))
        elif len(parca) == 3 and parca[2].isdigit() and (not icerik or pos + int(parca[2]) <= len(ham)):
            boyut = int(parca[2])
            blob = parca[1] == b"blob"
            kayit.append(("blob", parca[0].decode("ascii", "replace"), boyut, ham[pos:pos + boyut] if icerik and blob else None)
                         if blob else ("diger",))
            pos += boyut + 1 if icerik else 0
        else:
            break
    return kayit + [None] * (n - len(kayit))


def _dogus_cikar(kok, shalar, yol, kayitlar, icerik, temiz, onb, bas, atlanan):
    """Bir dosyanin commit kayitlari (`_dogus_cat_ayikla`) -> [(satirlar | None, sebep)] ya da None (sure butcesi asildi: dosya `atlanan`a
    yazilir). (None, None) = dosya o commit'te YOK: `missing` yalniz `ls-tree` ONAYLARSA (kayip/bozuk nesne cat-file'da da `missing`
    ve exit 0 basar) · (None, sebep) okunamadi/cikarilamadi. Ayni blob + AYNI cikarici bir kez cikarilir (.ts / .tsx ayri)."""
    import time
    dil = _ADRES_UZANTI.get(os.path.splitext(yol)[1].lower())
    cikarici = _adres_cikarici_dili(yol, dil)
    cikti = []
    for sha, k in [(shalar[i], k_) for i, k_ in enumerate(kayitlar)]:
        if k is None or k[0] == "diger" or (k[0] == "YOK" and not temiz):
            cikti.append((None, "GIT_OKUNAMADI"))
        elif k[0] == "YOK":
            t = _dogus_git(kok, "ls-tree", "-z", sha, "--", yol)
            cikti.append((None, None) if t.returncode == 0 and not t.stdout.strip(b"\0") else (None, "GIT_OKUNAMADI"))
        elif k[2] > _ADRES_DOSYA_TAVAN:
            cikti.append((None, "BUYUK"))
        else:
            if (k[1], cikarici) not in onb:
                if time.monotonic() - bas > _DOGUS_BUTCE:
                    atlanan.add(yol)
                    return None
                onb[(k[1], cikarici)] = _damga_ham_satirlar(yol, icerik[k[1]], dil) if k[1] in icerik else (None, "GIT_OKUNAMADI")
            cikti.append(onb[(k[1], cikarici)])
    return cikti


def _dogus_spec(sha, onek, yol):
    """`git cat-file` girdi satiri: `<sha>:<kok-oneki><yol>` (kok git deposunun ALT dizini ise `--show-prefix` onegi)."""
    return "%s:%s%s\n" % (sha, onek, yol)


def _dogus_temiz(r):
    """git cagrisi HATASIZ mi: exit 0 + bos stderr (kayip/bozuk nesne `cat-file`da da `missing` + exit 0 basar: onay `ls-tree`den)."""
    return r.returncode == 0 and not (r.stderr or b"").strip()


def _dogus_secilen(ust):
    """`--batch-check` kayitlari -> [(oid, ilk kayit sirasi)]: yalniz <= `_ADRES_DOSYA_TAVAN` ve AYRI oid'li blob'lar (ayni icerik 1 kez)."""
    secilen, gorulen = [], set()
    for i, k in enumerate(ust):
        if k is not None and k[0] == "blob" and k[2] <= _ADRES_DOSYA_TAVAN and k[1] not in gorulen:
            gorulen.add(k[1])
            secilen.append((k[1], i))
    return secilen


def _dogus_okuma(kok, gecerli, ac, shalar):
    """`gecerli` dosyalar x `shalar` -> (ust: `gecerli` x `shalar` sirasiyla `--batch-check` kayitlari, icerik {oid: bayt} [yalniz
    <= `_ADRES_DOSYA_TAVAN` ve ayri oid'li blob'lar `--batch`le OKUNUR], temiz: iki cagri da exit 0 + bos stderr) ya da None (kok
    oneki okunamadi)."""
    p = _dogus_git(kok, "rev-parse", "--show-prefix")
    if p.returncode != 0:
        return None
    onek = p.stdout.decode("utf-8", "replace").strip()
    liste = [(y, s) for y in gecerli for s in shalar]
    c = _dogus_git(kok, "cat-file", "--batch-check",
                   girdi="".join(_dogus_spec(s, onek, ac[y]) for y, s in liste).encode("utf-8"))
    ust = _dogus_cat_ayikla(c.stdout, len(liste), False) if c.returncode == 0 else [None] * len(liste)
    secilen, temiz, icerik = _dogus_secilen(ust), _dogus_temiz(c), {}
    if secilen:
        r = _dogus_git(kok, "cat-file", "--batch",
                       girdi="".join(_dogus_spec(liste[i][1], onek, ac[liste[i][0]]) for _o, i in secilen).encode("utf-8"))
        govde = _dogus_cat_ayikla(r.stdout, len(secilen), True) if r.returncode == 0 else [None] * len(secilen)
        icerik = dict((oid, govde[j][3]) for j, (oid, _i) in enumerate(secilen)
                      if govde[j] is not None and govde[j][0] == "blob" and govde[j][1] == oid)
        temiz = temiz and _dogus_temiz(r)
    return ust, icerik, temiz


def _dogus_toplu(kok, yollar, shalar, bas, atlanan):
    """`yollar` x `shalar` surumlerini `git cat-file` ile okur (SABIT sayida cagri: `_dogus_okuma`; girdi stdin) -> {yol: [(satirlar |
    None, sebep)]} (HEAD once). Defter yolundaki `%XX` kacislari cozulur; yolda satir sonu / kok disi yol varsa o dosya OKUNAMADI
    sayilir. Sure butcesi (`bas`tan) YENI bir blob cikarilirken asilirsa o dosya `atlanan`a yazilir (`_dogus_cikar`; sonuctan DUSER)."""
    cikti = dict((y, [(None, "GIT_OKUNAMADI")] * len(shalar)) for y in yollar)
    ac = dict((y, _damga_yol_ac(y)) for y in yollar)
    gecerli = [y for y in yollar if "\n" not in ac[y] and not ac[y].startswith("/") and ".." not in ac[y].split("/")]
    okuma = _dogus_okuma(kok, gecerli, ac, shalar) if gecerli else None
    if okuma is None:
        return cikti
    ust, icerik, temiz = okuma
    onb = {}
    for j, y in enumerate(gecerli):
        s = _dogus_cikar(kok, shalar, ac[y], ust[j * len(shalar):(j + 1) * len(shalar)], icerik, temiz, onb, bas, atlanan)
        if s is not None:
            cikti[y] = s
    return cikti


def _dogus_girdi(cozum, karar):
    """K1 cozumleri + K1 KARARLARI -> ([(metin, tur, [(yol, tam)])], [COKLU ad metinleri], [DEFTER_BAYAT metinleri]): K3'te TEK (`yol:N`)
    ve BIRLESIK (ad) cozulen her belirtec taranir — K1 hukmuyle TUTARLI: K1 `COKLU` (canli tanim sayisi > tavan) dediyse K3 de
    `OLCULEMEDI (<ad> COKLU)` der; kismi aday kaybi (`DEFTER_BAYAT`: tasinmis/silinmis aday, defter bayat) eksik kumeden degisim/silinme
    hukmu VERMEZ; defterde tavandan cok tanimli adlar taranmaz."""
    sembol, coklu, bayat = [], [], []
    for (m, t), c in sorted(cozum.items()):
        k = karar.get((m, t), ("", None, 0))
        if (c[0] in ("tek", "birlesik") or (c[0] == "yok" and t == "ad")) and k[0] == "olculemedi" and k[1] == "DEFTER_BAYAT":
            bayat.append(m)
        elif c[0] in ("tek", "birlesik") and k[0] == "coklu" and t == "ad":
            coklu.append(m)
        elif c[0] == "tek":
            sembol.append((m, t, [(c[1], c[2])]))
        elif c[0] == "birlesik":
            sembol.append((m, t, list(c[1])))
        elif c[0] == "coklu" and t == "ad":
            coklu.append(m)
    return sembol, coklu, bayat


def _dogus_degisim(kume):
    """`kume[g][j]` = g. tanim grubunun (yol, tam) j. surumdeki govde izleri COKLU KUMESI (j=0 HEAD) -> (esit, degisim, x, s, dagilim,
    toplam): `esit` = ARDISIK iki surum arasinda kume FARKLI olan en kucuk k (eski `iz[k] != iz[k+1]` kurali: ekleme/silme/degisim) ·
    `degisim` = HEAD'deki bir tanimin govdesinin c_k'de olup c_(k+1)'de OLMADIGI (kumulatif kesisimin c_(k+1)'de kuculdugu) en kucuk k ·
    `x` = HEAD'deki tanimlardan pencere surumlerinin HEPSINDE ayni govdeyle bulunmayanlar (kesisim) · `s` = pencerede SILINEN tanim
    sayisi (bir surumdeki tanim sayisinin HEAD'inkini asan kismi) · `dagilim` {k: o k'de degisen tanim sayisi} · `toplam` = HEAD'deki
    tanim sayisi."""
    from collections import Counter
    esit, x, s, toplam, dagilim = None, 0, 0, 0, {}
    for g in kume:
        p, bas = Counter(g[0]), sum(g[0].values())
        toplam += bas
        n = min(_DOGUS_N, len(g) - 1)
        s += max([0] + [sum(v.values()) - bas for v in g[:n + 1]])
        for k in range(n):
            q = p & g[k + 1]
            if g[k] != g[k + 1] and (esit is None or k < esit):
                esit = k
            if sum(q.values()) < sum(p.values()):
                dagilim[k] = dagilim.get(k, 0) + sum(p.values()) - sum(q.values())
            p = q
        x += bas - sum(p.values())
    return esit, (min(dagilim) if dagilim else None), x, s, dagilim, toplam


def _dogus_calisma(m, gruplar, kume, calisma):
    """Calisma agaci hukmu -> satirlar. `calisma[yol]` = (izler dict | None, sebep): cikarilamadiysa `commit'lenmemis` hukmu VERILMEZ
    (OLCULEMEDI); COKLU aday kumesinde dosya YOK ise sebep DEFTER_BAYAT (defter eskimis / dosya tasinmis; tekil adda eski metin)."""
    for y, _t in gruplar:
        if calisma[y][0] is None:
            return ["DOGUSTA BAYAT: OLCULEMEDI (%s: %s)" % (m, "DEFTER_BAYAT" if calisma[y][1] == "DOSYA_YOK" and len(gruplar) > 1
                                                              else "calisma agaci cikarilamadi")]
    if any(sorted(calisma[y][0].get(tam, ())) != sorted(kume[i][0].elements()) for i, (y, tam) in enumerate(gruplar)):
        return ["DIKKAT: %s commit'lenmemis degisiklik tasiyor" % m]
    return []


def _dogus_ne(k):
    return "son commit'te degisti" if k == 0 else "%d commit once degisti" % k


def _dogus_satir(m, t, sayim, shalar):
    """`_dogus_degisim` sonucu -> degisim satirlari. TEK tanim / `yol:N`: eski metin BAYT-BAYT (ardisik surumlerde ilk farklilik:
    degisim/ekleme/SILME). BIRLESIK (ad, 2+ tanim): TEK satir `<k> tanimdan <x>'u <ne> (<sha>)` (HER tanim taranir; commit = EN YAKIN
    degisim; pencerede silinen `(+s silinen)`, hepsi ayni yasta degilse `(en yakin; n tanim daha eski)`); yalniz silinen varsa
    `pencerede s tanim silindi`."""
    esit, degisim, x, s, dagilim, toplam = sayim
    if t != "ad" or toplam <= 1:
        return ["DIKKAT: %s govdesi %s (%s) - iddiayi kodla teyit et" % (m, _dogus_ne(esit), shalar[esit][:7])] if esit is not None else []
    if x:
        ek = (" (+%d silinen)" % s if s else "") + (" (en yakin; %d tanim daha eski)" % (x - dagilim[degisim]) if dagilim[degisim] < x else "")
        return ["DIKKAT: %s %d tanimdan %d'%s %s (%s)%s - iddiayi kodla teyit et" % (
            m, toplam, x, _BIRLESIK_EK.get(x, "i"), _dogus_ne(degisim), shalar[degisim][:7], ek)]
    if s:
        return ["DIKKAT: %s pencerede %d tanim silindi (%s, %s) - iddiayi kodla teyit et" % (
            m, s, "son commit'te" if esit == 0 else "%d commit once" % esit, shalar[esit][:7])]
    return []


def _dogus_sembol(m, t, gruplar, surum_onb, shalar, calisma):
    """Bir belirtecin satirlari. `gruplar` = [(yol, tam)]; `surum_onb[yol][j]` = (satirlar | None, sebep) j=0 HEAD."""
    from collections import Counter
    for y in sorted({y for y, _t in gruplar}):
        for satirlar_, sebep in surum_onb[y]:
            if satirlar_ is None and sebep:
                return ["DOGUSTA BAYAT: OLCULEMEDI (%s: %s)" % (m, sebep)]
    kume = [[Counter(r[3] for r in (s or ()) if r[0] == tam) for s, _se in surum_onb[y]] for y, tam in gruplar]
    return _dogus_satir(m, t, _dogus_degisim(kume), shalar) + _dogus_calisma(m, gruplar, kume, calisma)


def _dogus_izinli(semboller):
    """Git gecmisi sorulacak dosyalar (en cok `_DOGUS_DOSYA_TAVAN`): belirtecler EN AZ dosyali once (tekil ad, birlesik bir adin dosyalari
    yuzunden dusmesin), esitlikte ada gore (determinist); dosyalari tavana SIGMAYAN belirtec hukumsuz kalir (adiyla beyan edilir)."""
    secilen = set()
    for _m, _t, g in sorted(semboller, key=lambda s: (len({y for y, _tam in s[2]}), s[0], s[1])):
        yeni = {y for y, _tam in g} - secilen
        if len(secilen) + len(yeni) <= _DOGUS_DOSYA_TAVAN:
            secilen |= yeni
    return secilen


def _dogus_hepsi(kok, semboller, onbellek):
    """`semboller` = [(metin, tur, [(yol, tam)])] (sirali; K1'de TEK/BIRLESIK cozulenler) -> konsol satirlari."""
    import time
    if not semboller:
        return []
    shalar, sebep = _dogus_gecmis(kok)
    if shalar is None:
        return ["DOGUSTA BAYAT: OLCULEMEDI (%s)" % sebep]
    dosyalar = sorted({y for _m, _t, g in semboller for y, _tam in g})
    atlanan, cikti, tavan_adlar, sure_adlar = set(), [], [], []
    surum_onb = _dogus_toplu(kok, sorted(_dogus_izinli(semboller)), shalar, time.monotonic(), atlanan)
    for m, t, gruplar in semboller:
        yollar = sorted({y for y, _tam in gruplar})
        if any(y not in surum_onb for y in yollar):
            tavan_adlar.append(m)
        elif any(y in atlanan for y in yollar):
            sure_adlar.append(m)
        else:
            izler = dict((y, _damga_izler(kok, y, onbellek)) for y in yollar)
            cikti += _dogus_sembol(m, t, gruplar, surum_onb, shalar, izler)
    if len(dosyalar) > _DOGUS_DOSYA_TAVAN:
        cikti.append("DOGUSTA BAYAT: OLCULEMEDI (%d dosya: git gecmisi yalniz en cok %d dosya icin soruldu; hukumsuz: %s)"
                     % (len(dosyalar), _DOGUS_DOSYA_TAVAN, _dogus_adlar(tavan_adlar)))
    if atlanan:
        cikti.append("DOGUSTA BAYAT: OLCULEMEDI (%d dosya: %d sn sure butcesi asildi; hukumsuz: %s)"
                     % (len(atlanan), _DOGUS_BUTCE, _dogus_adlar(sure_adlar)))
    return cikti


def _dogus_adlar(adlar):
    """Hukumsuz kalan belirtecler: en cok 5 ad + `+N daha` (bos: `-`)."""
    return (", ".join(adlar[:5]) + (" +%d daha" % (len(adlar) - 5) if len(adlar) > 5 else "")) if adlar else "-"


def _dogus_guvenli(kok, semboller, onbellek, coklu=(), bayat=()):
    """`_dogus_hepsi` + KISIT 6-3: istisna (SystemExit, git zaman asimi dahil) `OLCULEMEDI`dir ve damga/`not` hukumlerini ETKILEMEZ.
    `coklu`: tavandan cok tanimli adlar (git'e SORULMAZ; `OLCULEMEDI (<ad> COKLU)` beyani) · `bayat`: kismi aday kaybi (defter bayat:
    eksik kumeden degisim hukmu VERILMEZ; `OLCULEMEDI (<ad>: DEFTER_BAYAT)`)."""
    try:
        return (["DOGUSTA BAYAT: OLCULEMEDI (%s COKLU)" % m for m in coklu]
                + ["DOGUSTA BAYAT: OLCULEMEDI (%s: DEFTER_BAYAT)" % m for m in bayat] + _dogus_hepsi(kok, semboller, onbellek))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - KISIT 6-3: dogusta bayat istisnasi OLCULEMEDI'dir
        return ["DOGUSTA BAYAT: OLCULEMEDI (%s)" % type(e).__name__]
# ==== PARMAK IZLI ATIF (P5) SON ====


def _boru_koptu_mu(e):
    """Bu OSError bir BORU KOPMASI mi, yoksa GERCEK bir yazma hatasi mi?

    Y-3 (Faz A, dokunus 3) — OLCULDU, tahmin degil. faz0/boru_probu.py,
    CI run #5, windows-latest py3.11 VE py3.13, stderr OKUNARAK:
        head -1/-3/-5/-20 -> OSError: [Errno 22] Invalid argument
    Yani Windows kirik boruda `BrokenPipeError` DEGIL, ham `OSError` errno
    **22 (EINVAL)** atiyor. Eski kosul yalniz `errno == EPIPE` (32) idi ve
    Windows'ta HIC eslesmiyordu; istisna `raise` ile disari siziyordu. Sonuc
    tek kok sebep, IKI ayri yuzey:
        py3.11 -> kapanista "Exception ignored" -> Py_FinalizeEx duser -> exit 120
        py3.13 -> main() disina cikar -> `except BaseException` -> exit 3
    Her ikisinde de KIRMIZI kapi hukmu (exit 1) kayboluyordu.

    EINVAL **YALNIZ Windows'ta** boru kopmasi sayilir. Linux/macOS'ta EINVAL
    bambaska bir sey demektir (hizalama, gecersiz bayrak) ve onu yutmak GERCEK
    bir hatayi gizlerdi — yani olculmemis bir korluk acardi. Bu yuzden platform
    kosulu var: bu fonksiyonun POSIX davranisi eskisiyle BIT BIT AYNIDIR.

    ENOSPC (disk dolu) BILEREK yutulmaz: onu yutmak B4-1'in tam tersi bir kusur
    uretirdi — arac "yazdim" der, yazmamis olurdu."""
    kod = getattr(e, "errno", None)
    if kod == _errno.EPIPE:
        return True
    if sys.platform == "win32":
        if kod == _errno.EINVAL:                      # 22 — olculen hal
            return True
        # ERROR_BROKEN_PIPE / ERROR_NO_DATA: ayni sinifin oteki iki yuzu.
        # OLCULMEDI (run #5'te EINVAL geldi); savunma amacli, ADDITIVE.
        if getattr(e, "winerror", None) in (109, 232):
            return True
    return False


class _KirikBoruyaDayanikliAkis:
    """stdout sarmalayicisi: TUKETICI boruyu kapatinca komut COKMEZ, SUSAR.

    BAGIMSIZ DENETIM (v2.4 ic tur) — `os._exit(0)` UC ayri YUKSEK kusur uretti:
      (Y-2) `kapi | head`: rapor buyukse yazma ortasinda BrokenPipeError olusuyor,
            KIRMIZI kapi exit 0 donuyordu. Yani `| head` eklemek sahte YESIL uretiyor
            ve CI "dagitima uygun" saniyordu. Ustelik davranis cikti BOYUTUNA bagliydi.
      (Y-3) `derle | head`: yazma komutu is ORTASINDA olup exit 0 donuyordu; arsive
            yazilmis ama canliya islenmemis YARIM durum "basari" gorunuyordu.
      (Y-4) `os._exit` atexit'i atliyordu (kilit sizintisi; elle cagirarak kapatildi).
    Dogru cozum cikis kodunu degistirmek degil, kirik boruyu YAZMA KATMANINDA
    yutmaktir: komut kendi isini bitirir ve KENDI hukmunu (dogru cikis kodunu) verir.
    Boru koptuktan sonraki ciktiyi kimse okumuyor; sessizce devnull'a gider."""

    def __init__(self, akis):
        self._a = akis
        self._kirik = False

    def _dusur(self):
        self._kirik = True
        try:
            self._a = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            self._a = None
        # Y-3 (Faz A, dokunus 2): boru koptugu ANDA alttaki fd'yi de devnull'a
        # cevir. Sebep: bu nesneyi degistirmek YETMIYOR — yorumlayici KAPANISTA
        # akislari yeniden flush eder ve o flush kopmus boruya giderse CPython
        # cikis kodunu 120'ye ZORLAR (Py_FinalizeEx basarisiz). Olculdu:
        # CI run #3, windows py3.11 -> `kapi | head` KIRMIZI iken [120,120,120].
        # fd devnull'a bakiyorsa kapanis flush'i artik patlayacak bir yere yazmaz.
        _bpe_sessizlestir()

    def write(self, s):
        if self._a is None:
            return len(s)
        try:
            return self._a.write(s)
        except (BrokenPipeError, ValueError):
            self._dusur(); return len(s)
        except OSError as e:
            if _boru_koptu_mu(e):
                self._dusur(); return len(s)
            raise

    def flush(self):
        if self._a is None:
            return
        try:
            self._a.flush()
        except (BrokenPipeError, ValueError):
            self._dusur()
        except OSError as e:
            if _boru_koptu_mu(e):
                self._dusur()
            else:
                raise

    def __getattr__(self, ad):
        return getattr(self._a, ad)

def _bpe_sessizlestir():
    """Yorumlayici kapanista stdout'u flush ederken ikinci bir hata basmasin."""
    try:
        _dn = os.open(os.devnull, os.O_WRONLY)
        os.dup2(_dn, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass


# Y-3: komutun HESAPLADIGI hukum. None = henuz hesaplanmadi.
# Boru koptugunda hukum ATILMAZ; `_guvenli_calistir` buradan geri alir.
_HUKUM = [None]


def _cikisi_guvenceye_al():
    """Y-3 (Faz A, dokunus 2) — hukum HESAPLANDIKTAN sonra, yorumlayici
    kapanisindan ONCE cagrilir. Bu noktadan sonra stdout'a yazilacak hicbir sey
    hukmu degistiremez; amac kapanistaki flush'in hukmu KAYBETTIRMESINI onlemek.

    Sira onemli: once FLUSH (boru saglamsa cikti gercekten gider; kopmussa
    sarmalayici yutar), SONRA fd devnull'a. Ters sirada bekleyen tampon
    devnull'a giderdi — yani kusuru duzeltirken CIKTIYI YUTARDIK."""
    for akis in (sys.stdout, sys.stderr):
        try:
            akis.flush()
        except Exception:                       # noqa: BLE001
            pass
    _bpe_sessizlestir()

def _cikti_kodlamasini_guvenceye_al():
    """Fable Bolum D: Windows'ta stdout konsol kod sayfasina (cp1254) duser ve
    ✓ / ✗ / → karakterleri orada YOKTUR -> yonlendirilmis ciktida UnicodeEncodeError
    ile COKER. reconfigure ile utf-8'e cekiyoruz; olmuyorsa errors='replace' ile
    en azindan cokmeyi engelliyoruz."""
    for akis in (sys.stdout, sys.stderr):
        try:
            akis.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                akis.reconfigure(errors="replace")
            except Exception:
                pass


# IS_EMRI_TAKMA_AD_BEYAZ_LISTE.md KALEM 1 (1 Eki 2026, Onur kilidi — Set A): komutlarin Turkce adi KANONIK
# kalir; Ingilizce TAKMA AD bu sozlukte TEK YERDE durur ve `main()` `add_parser(aliases=...)`i buradan okur.
# YALNIZ KOMUT ADI: bayraklar Turkce kalir. `hook` takma adsizdir. Bu sozluk bir kapinin BEKLENTISI DEGILDIR:
# `faz0/readme_mutanti.py` KAPI-4 beklenen eslemeyi README tablosundan ayiklar (paylasilan kural = paylasilan
# korluk). Degistirmek ADR ister (`denetim/2026-10-01_takma-ad-ve-paket-beyaz-liste.md`).
_KOMUT_TAKMA_AD = {
    "kur": "init",
    "devral": "adopt",
    "bloklastir": "mark-blocks",
    "bolum-kur": "add-sections",
    "not": "note",
    "derle": "compile",
    "emekli": "retire",
    "karar": "decide",
    "muhur": "seal",
    "korunan": "protect",
    "kapi": "gate",
    "isir": "bite",
    "surum": "version",
    "skill-kur": "install-skill",
    "paket": "package",
}


def _takma_ad(komut):
    """`add_parser(aliases=...)` icin: komutun Ingilizce takma adi (liste); takma adsiz komutta bos liste."""
    ad = _KOMUT_TAKMA_AD.get(komut)
    return [ad] if ad else []


def main():
    _cikti_kodlamasini_guvenceye_al()
    # Kirik boru artik YAZMA katmaninda yutulur; komut kendi hukmunu verir.
    if not isinstance(sys.stdout, _KirikBoruyaDayanikliAkis):
        sys.stdout = _KirikBoruyaDayanikliAkis(sys.stdout)
    # A-3 (PAKETLEME SONRASI IC DENETIM, v2.4.1): sarmalayici YALNIZ stdout'a
    # takilmisti. Oysa kodda 8 ayri `sys.stderr.write(` var ve bunlardan biri
    # (`yol_on_kontrol`un hardlink uyarisi) acikca "islem SURUYOR" diyen bir
    # NOT'tur. Olculdu: tuketicisi kapanmis bir stderr'de `not` komutu exit 0
    # yerine exit 2 veriyor ve FRAGMANI HIC YAZMIYORDU — yani "raporla,
    # durdurma" diyen bir uyari komutu tumden iptal ediyordu. Y-2/Y-3'un ta
    # kendisi, sadece oteki akista. Ustelik kendi testim bunu goremiyordu:
    # t_y42'nin Y-2/Y-3 senaryolari stderr=DEVNULL ile kosuyordu.
    if not isinstance(sys.stderr, _KirikBoruyaDayanikliAkis):
        sys.stderr = _KirikBoruyaDayanikliAkis(sys.stderr)
    ap = argparse.ArgumentParser(prog="hafiza.py",
                                 description="PROJE HAFIZA DUZENI v2 — tasinabilir motor")
    ap.add_argument("--kok", help="proje koku (yoksa HAFIZA_KOK ya da .hafizarc aranir)")
    alt = ap.add_subparsers(dest="komut", required=True)

    p = alt.add_parser("kur", aliases=_takma_ad("kur"), help="duzeni kurar (idempotent)")
    p.add_argument("--kok"); p.add_argument("--ad")
    p.add_argument("--yine-de", dest="yine_de", action="store_true",
                   help="baska aracin defteri taninsa bile kur (zincire duser)")
    p.add_argument("--asistan", nargs="?", const="*", default=None, metavar="ANAHTAR[,ANAHTAR]",
                   help="OPT-IN: AGENTS.md/GEMINI.md/.cursor/rules/hafiza-kur.mdc/.github/copilot-instructions.md'ye isaretci blogu (agents,gemini,cursor,copilot)")
    p.set_defaults(fn=cmd_kur)

    p = alt.add_parser("devral", aliases=_takma_ad("devral"), help="ilerlemis/mevcut sistemi olan projeyi v2'ye devralir")
    p.add_argument("--kok"); p.add_argument("--ad"); p.add_argument("--canli")
    p.add_argument("--kesif", action="store_true", help="KURU PROVA: envanteri ve rol eslemesini basar, TEK BAYT yazmaz")
    p.add_argument("--esle", help="rol kilidi: canli=<dosya>[,kural=<dosya>,gunluk=…,indeks=…,disarida=…]")
    p.add_argument("--asistan", nargs="?", const="*", default=None, metavar="ANAHTAR[,ANAHTAR]",
                   help="OPT-IN: asistan dosyalarina isaretci blogu (agents,gemini,cursor,copilot); --kesif yazacagini basar")
    p.set_defaults(fn=cmd_devral)

    p = alt.add_parser("bloklastir", aliases=_takma_ad("bloklastir"), help="devralinan bolumleri geriye donuk blok isaretine alir")
    p.add_argument("--kok"); p.add_argument("--uygula", action="store_true")
    p.set_defaults(fn=cmd_bloklastir)

    p = alt.add_parser("bolum-kur", aliases=_takma_ad("bolum-kur"), help="devral sonrasi eksik zorunlu bolumleri (derle+H6 icin) canliya ekler")
    p.add_argument("--kok")
    p.add_argument("--dene", action="store_true", help="KURU PROVA: ne ekleyecegini basar, TEK BAYT yazmaz")
    p.set_defaults(fn=cmd_bolum_kur)

    p = alt.add_parser("not", aliases=_takma_ad("not"), help="gunluk/ altina fragman yazar")
    p.add_argument("--kok"); p.add_argument("--konu", required=True)
    p.add_argument("--tur", default="durum")
    p.add_argument("--metin"); p.add_argument("--oturum")
    p.add_argument("--yeni-konu", dest="yeni_konu",
                   help="konu sozlukte yoksa: aciklamasiyla birlikte ekler")
    p.set_defaults(fn=cmd_not)

    p = alt.add_parser("derle", aliases=_takma_ad("derle"), help="fragmanlari canliya isler, sonra arsive tasir")
    p.add_argument("--kok")
    p.add_argument("--bos-serbest", dest="bos_serbest", action="store_true",
                   help="hic fragman yoksa hata verme (bilincli bos tur)")
    p.set_defaults(fn=cmd_derle)

    p = alt.add_parser("emekli", aliases=_takma_ad("emekli"), help="canlidan arsive byte-birebir tasir (geri alinabilir)")
    p.add_argument("--kok"); p.add_argument("aralik")
    p.add_argument("--hedef"); p.add_argument("--not", dest="not_")
    p.set_defaults(fn=cmd_emekli)

    p = alt.add_parser("karar", aliases=_takma_ad("karar"), help="yeni ADR acar")
    p.add_argument("--kok"); p.add_argument("--baslik", required=True)
    p.add_argument("--konu"); p.add_argument("--yerine")
    p.set_defaults(fn=cmd_karar)

    p = alt.add_parser("muhur", aliases=_takma_ad("muhur"), help="defter degisikligini zincire muhurler")
    p.add_argument("--kok"); p.add_argument("gerekce")
    p.set_defaults(fn=cmd_muhur)

    p = alt.add_parser("korunan", aliases=_takma_ad("korunan"), help="bir blogu KORUNAN ilan eder (H8)")
    p.add_argument("--kok"); p.add_argument("--dosya", required=True)
    p.add_argument("--bas", required=True); p.add_argument("--son", required=True)
    p.add_argument("--gerekce", required=True)
    p.set_defaults(fn=cmd_korunan)

    p = alt.add_parser("kapi", aliases=_takma_ad("kapi"), help="H0..H16 kapilarini kosar")
    p.add_argument("--kok"); p.add_argument("--siki", action="store_true")
    p.add_argument("--kapsam-zorla", dest="kapsam_zorla", action="store_true",
                   help="OLCULEMEDI varsa exit 5 (CI icin; hukum yine YESIL SINIRLI)")
    p.set_defaults(fn=cmd_kapi)

    p = alt.add_parser("isir", aliases=_takma_ad("isir"), help="kapilarin isirdigini mutantla kanitlar")
    p.add_argument("--kok"); p.set_defaults(fn=cmd_isir)

    p = alt.add_parser("surum", aliases=_takma_ad("surum"), help="motorun surumunu ve KENDI SHA256'sini basar")
    p.set_defaults(fn=cmd_surum)

    p = alt.add_parser("skill-kur", aliases=_takma_ad("skill-kur"),
                       help="skill'i Claude Code'un skill klasorune KOPYALAR + olcer (var olan farkliysa durur)",
                       epilog=_SKILL_KUR_KODLAR, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--proje", help="kisisel yerine <kok>/.claude/skills/ altina kur")
    p.add_argument("--guncelle", action="store_true",
                   help="var olan FARKLI kurulumu <.claude>/hafiza-kur-yedek/ altina TASIR (silmez), sonra kurar")
    p.set_defaults(fn=cmd_skill_kur)

    p = alt.add_parser("paket", aliases=_takma_ad("paket"),
                       help="claude.ai / Cowork icin hafiza-kur.skill paketini URETIR + olcer "
                            "(stdlib zipfile, determinist; bash/zip gerekmez)",
                       epilog=_PAKET_KODLAR, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cikti", help="paketin yolu (varsayilan: <depo>/hafiza-kur.skill)")
    p.set_defaults(fn=cmd_paket)

    p = alt.add_parser("adres", aliases=_takma_ad("adres"),
                       help="kod adres defteri: tanim + cagiranlar (arsiv/hafiza/ADRES.tsv; Python/C#/Dart/TS-JS; "
                            "stdlib, desen tabanli)",
                       epilog=_ADRES_KODLAR, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--kok", default=argparse.SUPPRESS)          # `--kok X adres ...` (alt komuttan ONCE) de gecerli kalir
    p.add_argument("ad", nargs="?", help="aranacak ad (tam ya da kismi; `Sinif.uye` nitelikli de olur)")
    p.add_argument("--kur", action="store_true", help="ADRES.tsv'yi (yeniden) uretir: git'in IZLEDIGI kod dosyalari")
    p.add_argument("--mahalle", help="dizin ya da yol oneki: o onekteki tanimlarin tek satirlik listesi")
    p.set_defaults(fn=cmd_adres)

    p = alt.add_parser("hook", aliases=_takma_ad("hook"), help="git pre-commit kapisini kurar")
    p.add_argument("--kok")
    p.add_argument("--kur", action="store_true", help="(varsayilan davranis)")
    p.add_argument("--zorla", action="store_true", help="var olan hook'un uzerine yaz")
    p.set_defaults(fn=cmd_hook)

    a = ap.parse_args()
    # Y-3: hukum ONCE hesaplanir ve KAYDEDILIR, sonra cikis guvenceye alinir,
    # EN SON cikilir. Eskiden tek satirdi (`sys.exit(a.fn(a) or 0)`) ve hukum
    # yorumlayici kapanisina kadar korumasiz kaliyordu.
    _HUKUM[0] = a.fn(a) or 0
    _cikisi_guvenceye_al()
    sys.exit(_HUKUM[0])


def _guvenli_calistir():
    """SON AG — BAGIMSIZ DENETIMIN IKINCI TURUNUN DERSI.

    Y-3'te "ham traceback sinifi kapandi" DEDIM; yanlisti. Bilinen yuzeyleri tek tek
    sarmak SINIFI kapatmaz — ayni ders (K-7 / L6351) ucuncu kez, farkli kilikta.
    Bir sinif ancak SINIRDA kapatilir. Burasi o sinir: hicbir istisna kullaniciya
    ham traceback olarak gitmez.

    Ama HATA YUTULMAZ: tam iz bir dosyaya yazilir, yolu ekranda soylenir. Ciplak
    'except' ile susmak, ham traceback'ten daha kotu olurdu."""
    try:
        main()
    except SystemExit:
        raise                                   # oldur()/sys.exit — zaten temiz hukum
    except KeyboardInterrupt:
        sys.stderr.write("\nIPTAL EDILDI (Ctrl-C). Yarim kalan islem olabilir; "
                         "once: python hafiza.py kapi\n")
        sys.exit(130)
    except BrokenPipeError:
        # SON CARE. Normalde buraya HIC gelinmez: stdout `_KirikBoruyaDayanikliAkis`
        # ile sarilidir ve yazma hatasini yutup devnull'a gecer, komut TAMAMLANIR.
        # Buraya gelinirse hukum BILINMIYOR demektir; 0 DONMEYIZ (asagiyi oku).
        _bpe_sessizlestir()
        # Y-3 (Faz A, dokunus 2): hukum HESAPLANMISSA boru onu DEGISTIREMEZ.
        # Olculdu (CI run #3/#4, windows py3.13): `kapi | head` KIRMIZI iken
        # [3,3,3] donuyordu — yani GERCEK bir bulgu "ARAC KUSURU"na cevriliyordu.
        # Ayni sinif Linux'ta sarmalayici sokulerek birebir uretildi
        # (faz0/boru_probu.py sabotaji): borusuz=1, boruyla [3,3,3,3].
        if _HUKUM[0] is not None:
            sys.exit(_HUKUM[0])
        # A-2 (v2.4.1): hukum GERCEKTEN bilinmiyor (komut daha bitmemisti) —
        # bu bir kullanim hatasi (2) degil, OLCUM YAPILAMADI halidir.
        sys.exit(3)
    except RecursionError:
        # json ayristiricisi asiri ic-ice girdide boyle atar
        try:
            oldur("GIRDI COK DERIN IC ICE — ayristirilamadi (defter ya da yapilandirma "
                  "makul olmayan derinlikte). Dosyayi yedekten geri al.")
        except SystemExit:
            raise
        except BaseException:
            sys.exit(2)             # stderr yazilamiyorsa bile TEMIZ cikis kodu
    except BaseException as _hata:
        # KENDI ACTIGIMIZ REGRESYON (bagimsiz denetim, v2.4 ic tur):
        # `except OSError: ... raise` ayri bir dal olarak yazilmisti; oradaki `raise`
        # bir SONRAKI dala DUSMEZ, TRY'DAN DISARI CIKAR. Sonuc: EROFS/EACCES/ELOOP/
        # EIO gibi butun OSError'lar ham traceback olarak kullaniciya gitti ve son
        # agin kendi sozu ("hicbir istisna ham traceback olarak gitmez") YALAN oldu.
        # Ders: son agin ICINDE dallan, sinirda ASLA `raise` etme.
        if isinstance(_hata, OSError) and getattr(_hata, "errno", None) == _errno.ENOSPC:
            try:
                sys.stderr.write(
                    "HATA: DISK DOLU (ENOSPC) — islem tamamlanamadi.\n"
                    "  Bu bir ARAC kusuru degil; yazacak yer kalmamis.\n"
                    "  DIKKAT: yazma YARIDA kalmis olabilir; bu mesaj hicbir sey "
                    "vaat ETMEZ.\n"
                    "  Yer acip once durumu OLC: python hafiza.py kapi\n")
            except BaseException:
                pass
            sys.exit(3)
        # KALEM 2 (besli-paket/IS_EMRI_B4.md, B4-4, Onur kilidi 9 Eyl 2026
        # "Son agda izin sinifi dali"): ENOSPC'nin YANINA izin/dosya-sistemi
        # sinifi (EACCES/EPERM/EROFS) -- olculdu: bu sinif buraya hic dalsiz
        # dusuyor, asagidaki genel "BEKLENMEYEN DURUM — ARAC KUSURUDUR" metni ile
        # ham PermissionError'i kullaniciya gosteriyordu. Dogru dil motorda ZATEN
        # VAR (_yazma_on_kontrol: "Bu bir ARAC KUSURU DEGIL, dosya sisteminin
        # hukmudur") -- o dil buraya TASINIR. `_yazma_on_kontrol`/`kilit_al`
        # on-kontrolleri BU sinifi cogunlukla ONCEDEN yakalar; buraya dusen,
        # o on-kontrollerin KAPSAMADIGI bir yoldur (son savunma).
        if isinstance(_hata, OSError) and getattr(_hata, "errno", None) in (
                _errno.EACCES, _errno.EPERM, _errno.EROFS):
            try:
                _yol = getattr(_hata, "filename", None) or "?"
                sys.stderr.write(
                    "HATA: IZIN/DOSYA SISTEMI HATASI — islem tamamlanamadi.\n"
                    "  Yol: %s\n"
                    "  Bu bir ARAC kusuru degil; dosya sisteminin hukmudur.\n"
                    "  DIKKAT: yazma YARIDA kalmis olabilir; bu mesaj hicbir sey "
                    "vaat ETMEZ.\n"
                    "  CIKIS YOLU:  chmod u+w %s        (Windows:  attrib -r %s)\n"
                    "  Once durumu OLC: python hafiza.py kapi\n"
                    % (_yol, _yol, _yol))
            except BaseException:
                pass
            sys.exit(3)
        iz = _tb.format_exc()
        govde = ("hafiza.py %s · %s\nkomut: %s\n\n%s"
                 % (SURUM, _dt.datetime.now().isoformat(timespec="seconds"),
                    " ".join(sys.argv[1:]), iz))
        kayit_p = None
        for _hedef in _iz_hedefi():      # ilk YAZILABILEN aday; hicbiri olmayabilir
            try:
                with open(_hedef, "w", encoding="utf-8", newline="\n") as f:
                    f.write(govde)
                kayit_p = _hedef
                break
            except OSError:
                continue
        son = [s for s in iz.strip().split("\n") if s.strip()][-1]
        try:
            _yaz_hata(son, kayit_p)
        except BaseException:
            pass                    # stderr yazilamiyorsa bile TEMIZ cikis kodu ver
        # A-2 (v2.4.1): BEKLENMEYEN IC HATA ve IZIN HATASI (EACCES/EPERM/EROFS…)
        # buradan cikiyordu ve exit 2 — yani "kullanim hatasi" — veriyordu.
        # Belge ise "3 = olcum yapilamadi (disk dolu, IZIN YOK, beklenmeyen ic
        # hata)" diyordu. Uc halin ucu de ayni sinif: ISLEM TAMAMLANAMADI, HUKUM
        # YOK. 2 artik yalniz `oldur()`un verdigi TEMIZ KULLANIM/GIRDI hukmudur.
        sys.exit(3)

def _iz_hedefi():
    """B4-5 (Fable 4. tur, ORTA): hata izi KOSULSUZ `os.getcwd()` altina yaziliyordu.
    `--kok` baska yerdeyken orasi proje agacinin DISIDIR — `cli_yol_coz`'un
    "hafiza ve denetim izi proje agacinin DISINDA yasayamaz" sozlesmesinin ihlali,
    ve bunu yapan `kapi`, yani SALT-OKUMA olmasi gereken OLCUM komutu. Olculdu:
    cwd `/` iken iz `/hafiza_hata_izi.txt`e, motorun kaynak dizininde kosarken
    `skill/scripts/` altina dustu (mutlak yerel yollar + yigin izi; o dizin
    pekala baska birinin git deposu olabilir).

    Artik: iz proje agacinin ICINDE dogar ya da HIC DOGMAZ. Kok cozulememisse
    (cokme kok cozumunden ONCE olduysa) dosya yazilmaz, hukum yalniz stderr'e
    basilir — izi yazamamak ASIL HUKMU bastirmamalidir.

    Donus: aday yollarin listesi (bos olabilir). Cagiran ilk YAZILABILENI kullanir;
    hafiza dizini salt-okunur olabilir (cokmenin sebebi bizzat o olabilir) ve o
    halde kok denenir."""
    kok = _IZ_KOK[0]
    if not kok or not os.path.isdir(kok):
        return []
    adaylar = []
    for d in (_IZ_DIZIN[0], os.path.join(kok, "arsiv", "hafiza"), kok):
        if not d or not os.path.isdir(d) or d in adaylar:
            continue
        try:                      # hedef GERCEKTEN kok altinda mi (symlink dahil)
            if os.path.commonpath([os.path.realpath(d), os.path.realpath(kok)]) \
                    != os.path.realpath(kok):
                continue
        except (ValueError, OSError):
            continue
        adaylar.append(d)
    return [os.path.join(d, "hafiza_hata_izi.txt") for d in adaylar]


def _yaz_hata(son, kayit_p):
    sys.stderr.write(
            "HATA: BEKLENMEYEN DURUM — bu bir ARAC KUSURUDUR, senin dosyalarinin hukmu degil.\n"
            "  %s\n"
            "  DIKKAT: islem YARIDA kesildi. Dosyalarin DEGISMIS OLABILIR — bu mesaj\n"
            "  hicbir sey vaat ETMEZ. Ilk is: python hafiza.py kapi\n%s"
            % (son[:200],
               ("  Tam iz: %s\n" % kayit_p) if kayit_p else "  (iz dosyasi yazilamadi)\n"))

if __name__ == "__main__":
    import atexit
    atexit.register(kilit_birak)                # cikis yolu ne olursa olsun kilit birakilir
    _guvenli_calistir()
