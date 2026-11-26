# KBM Pokladňa — lokálna testovacia verzia 0.2

Samostatná webová aplikácia na internú evidenciu **pokladní viacerých firiem v EUR**. Každá pokladňa má vlastný zostatok a nemennú históriu. Neobsahuje predajný terminál, eKasu, vystavovanie predajných bločkov, integráciu ENTITY ani účtovný import. Nie je nasadeným firemným ani certifikovaným účtovným systémom. Pracujte výlučne s fiktívnymi údajmi.

## Firmy, pokladne a prístupy

Predpripravené firmy sú **KBM, s.r.o.** a **KBM.digital, s.r.o.**, každá s vlastnou Hlavnou pokladňou. V hornej časti prehľadu vyberiete firmu a jej pokladňu. Zostatok, kniha, fyzické prepočty, prílohy, kontrola duplicít, storno a mesačný export patria vždy iba vybranej pokladni. Identifikátory KP sú jedinečné naprieč databázou; poradie preto môže mať v jednej pokladni medzery.

Správca otvorí **Firmy a prístupy**:

1. **Pridať firmu** vytvorí ďalšiu firmu a jej Hlavnú pokladňu.
2. **Pridať pokladňu** pridá konkrétnej firme napríklad trezor alebo kasu pobočky. Každá musí predstavovať samostatnú fyzickú hotovosť.
3. Pri používateľovi zaškrtne jednu alebo viac firiem a zvolí **Uložiť prístup**. Používateľ dostane prístup ku všetkým pokladniam týchto firiem podľa svojej roly. Bez pridelenej firmy neuvidí finančné údaje. Správca má prístup ku všetkým firmám.
4. **Nový používateľ** vytvorí účet zapisovateľa alebo účtovníctva s vybranými firmami. V tomto rozhraní sa nevytvárajú ďalší globálni správcovia.

Pridelenie sa kontroluje na serveri pri každej požiadavke, aj v už otvorenej relácii. Odobratie firmy zablokuje ďalšie čítanie, zápisy, prílohy a export tejto firmy; používateľ obnoví stránku alebo stav, aby sa aktualizovalo rozhranie. Zmeny prístupov sa zaznamenajú do nemenného `access_audit`; heslá sa do auditu nezapisujú.

Novú pokladňu otvorí správca potvrdením počiatočného fyzického stavu; môže byť aj 0 €. Vytvorenie firmy alebo pokladne samo nepridáva hotovosť. Prevod medzi dvoma kasami nie je automatizovaný a každá strana sa eviduje samostatne podľa skutočného presunu.

Pri prechode z verzie 0.1 sa pri štarte servera transakčne doplní schéma. Pôvodné pohyby a prepočty zostanú v Hlavnej pokladni firmy **KBM, s.r.o.**; existujúcim účtom sa zachová prístup k tejto firme. Prístup k ďalším firmám pridelí správca. Pred aktualizáciou vytvorte zálohu cez príkaz `backup` nižšie. V tomto pracovnom priestore bola záloha vytvorená aj pred migráciou.

## Spustenie

Potrebujete Python **3.11 alebo novší** s databázou časových pásiem `Europe/Bratislava` (na Linuxe býva súčasťou systému). Na Windows bez systémových časových pásiem nainštalujte `python -m pip install tzdata`. Samotná aplikácia používa iba štandardnú knižnicu Pythonu; nevyžaduje Node, externú databázu ani externú službu.

V adresári projektu:

```sh
python app.py init-demo --sample
python app.py serve
```

Otvorte **http://127.0.0.1:8000**. Príkaz `init-demo --sample` vytvorí testovacie účty a scenár 500 € + 180 € − 35 € = 645 €, fyzický prepočet 640 €, rozdiel −5 €. Bez `--sample` sa vytvoria iba účty; počiatočný stav potom potvrdí správca v rozhraní. Opätovná inicializácia existujúcich účtov dáta neprepíše.

Na Windows môžete namiesto `python` použiť launcher `py`. Ak príkaz `python` otvára Microsoft Store alebo sa nespustí, existujúcu pokladňu spustite cez `py app.py serve` a testy cez `py -m unittest discover -s tests -v`.

| Testovací účet | Rola | Heslo |
| --- | --- | --- |
| `spravca` | Správca | `Demo-KBM-2026!` |
| `zapisovatel` | Zapisovateľ | `Demo-KBM-2026!` |
| `uctovnictvo` | Čítanie a export | `Demo-KBM-2026!` |

Sú to samostatné fiktívne účty. Zdieľané ukážkové heslo ani testovacie prihlasovanie nie sú určené pre ostrú prevádzku. Účty sa nepárujú so skutočnými osobami. Heslá sa ukladajú ako PBKDF2-SHA256 so samostatnou náhodnou soľou; relácie majú 8-hodinovú platnosť a serverovú kontrolu roly. Chráňte lokálny počítač aj databázu.

Predvolená adresa servera je iba loopback. Parameter `--host` slúži pre kontrolované testovacie prostredie; test nevystavujte do verejnej siete. Zabudovaný WSGI server je vývojový. Pre tunajšiu internú kontrolu prehliadačom je pridaný `package.json` s príkazom `dev`; nejde o konfiguráciu produkčného hostingu.

## Ako sa používa

1. Správca vyberie firmu a konkrétnu fyzickú kasu, prepočíta ju a jednorazovo potvrdí jej počiatočný stav. Povolená je aj nula. Identifikácia kasy ostáva v prvom zápise.
2. **Príjem** zaznamenajte, keď hotovosť naozaj pribudne do tejto kasy. **Výdaj** zaznamenajte, keď z nej naozaj odíde. Aplikácia pridelí interné `KP-…`, čas servera a autora. V tejto prvej verzii sa pohyby nedatujú spätne.
3. Pri úhrade faktúry vyplňte faktúru a platiteľa. Pri náhrade firemného výdavku príjemcu peňazí a prípadne pôvodný dátum nákupu; finančný pohyb je až skutočná výplata z kasy.
4. K pohybu možno pridať najviac tri PDF/JPG/PNG/WebP súbory: každý do 5 MB, spolu do 8 MB. Ukladajú sa do databázy v tej istej transakcii ako pohyb. Nie je dostupné neskoršie dopĺňanie príloh.
5. **Prepočítať kasu** uloží fyzický stav, vtedajší evidovaný stav, rozdiel, autora, čas a posledné ID pohybu. Knihu neupraví. Ak medzi otvorením formulára a odoslaním pribudol pohyb, server odmietne starý prepočet. Obnovte stav a prepočítajte znova. Počas fyzického prepočtu sa musí zastaviť skutočný pohyb hotovosti.
6. Chybu opraví správca **stornom s dôvodom** a prípadne novým pohybom. Pôvodný riadok ani príloha sa nemažú a neprepisujú. Storno je nový opačný pohyb s väzbou na pôvodný. Dvojité storno, storno storna a storno počiatočného stavu nie sú povolené. Záporný zostatok nie je povolený ani pri storne.
7. Knihu možno filtrovať podľa mesiaca, smeru pohybu a textu. Prepočty majú samostatný prehľad. Po nových pohyboch karta výslovne upozorňuje, že posledný prepočet je historický.

### Faktúra a hotovostný doklad sú odlišné referencie

- Jedna faktúra môže mať viac pohybov. Zhodné číslo faktúry vytvorí upozornenie; legitímnu čiastkovú úhradu nezablokuje. Aplikácia nepozná celkovú hodnotu faktúry ani jej zostatok v ENTITY.
- Referencia jedného hotovostného dokladu má **zdroj**: vydavateľ/firma, konkrétna kasa, rok a rad. Samotné poradové číslo nie je globálne jedinečné. Pri vyplnenej referencii je zdroj povinný; treba používať dohodnutý konzistentný zápis.
- Opätovné zadanie rovnakej referencie v rovnakom zdroji iným používateľom alebo s novým request ID skončí upozornením **bez zápisu a bez zmeny zostatku**. Porovnanie zjednotí veľkosť písmen, medzery a Unicode NFKC.
- Ak je to tá istá platba, zápis zrušte. Iný skutočný pohyb sa môže uložiť až po výslovnom rozlíšení s konkrétnym dôvodom. Dôvod aj ID predchádzajúcich pohybov sa zachovajú v knihe a exporte. Je to kontrolný mechanizmus; odlišný nesprávne uvedený zdroj alebo chýbajúca referencia duplicitnú platbu sám neodhalí.
- Príklad overený testom: 100 € + 40 € + 40 € za faktúru F-100 s dvoma rôznymi dokladmi = 180 €. Opakovanie prvého dokladu druhým používateľom stav nezvýši.

## Roly a prílohy

| Činnosť | Správca | Zapisovateľ | Účtovníctvo |
| --- | --- | --- | --- |
| Kniha a fyzické prepočty – čítanie | áno | áno | áno |
| Príjem, výdaj, fyzický prepočet | áno | áno | nie |
| Jednorazový počiatočný stav | áno | nie | nie |
| Storno s dôvodom | áno | nie | nie |
| Stiahnutie prílohy | všetky | iba vlastné | všetky |
| Mesačný export vrátane príloh | áno | nie | áno |

Kontroly sú na serveri; skryté tlačidlo nie je hranica oprávnenia. Neprihlásený návštevník vidí iba prihlasovaciu stránku a statické súbory. Prihlasovacia cookie je HttpOnly a SameSite=Strict. Každý zápis potrebuje JSON, vlastnú hlavičku a CSRF token relácie. Pri HTTPS v kontrolovanom prostredí nastavte `KBM_SECURE_COOKIE=1`; predvolený lokálny test beží cez HTTP. Nie je tu e-mail, odosielanie údajov ani analytika tretej strany.

## Mesačný balík pre účtovníctvo

Správca alebo účtovníctvo vyberie mesiac a stiahne ZIP:

- `suhrn.csv`: počiatočný stav pred prvým dňom mesiaca, konečný stav po zahrnutých pohyboch, počet pohybov, čas exportu a časové pásmo;
- `pohyby.csv`: chronologické pohyby, ID, čas UTC aj deň v Bratislave, kategórie, podpísané sumy, priebežné zostatky, autor, dôvod, obe referencie, storno väzby, dôvody rozlíšených duplicít a cesty k prílohám;
- `prepocty.csv`: fyzické kontroly vrátane rozdielov a ID pohybu, ku ktorému sa vzťahujú;
- `doklady/…`: dostupné pôvodné prílohy pohybov v mesiaci;
- `CITAJTE.txt`: vysvetlenie exportu.

CSV má UTF-8 BOM a oddeľovač bodkočiarku; desatinné sumy v súbore majú bodku. Textové polia sú chránené pred interpretáciou ako tabuľkový vzorec. Export je konzistentný databázový snímok aj pri súbežnom zápise. Budúce storno starého pohybu je nový pohyb v novom mesiaci; pôvodný mesiac sa spätne finančne nemení. Pri stornovanom pohybe je viditeľné ID storna. Pôvodná príloha je v mesiaci pôvodného pohybu, do mesiaca storna sa nekopíruje.

## Databáza, opakovanie a záloha

Dáta a prílohy sú v `data/pokladna.sqlite3` (aj súbory SQLite WAL/SHM počas prevádzky). Obnovovanie stránky ani reštart servera ich nemaže. Sumy sú celé centy, čas servera je UTC a prevádzkový deň sa vypočíta cez IANA `Europe/Bratislava` vrátane letného času.

Zápisy používajú `BEGIN IMMEDIATE`; zostatok, duplicita, storno a prílohy sa posúdia a zapíšu v jednej transakcii. Databázový trigger navyše blokuje záporný zostatok. Triggery zakazujú UPDATE/DELETE finančných zápisov, prepočtov, príloh a záznamov idempotencie. Nechránia pred správcom samotného databázového súboru; ten je dôveryhodnou systémovou rolou.

Idempotencia je viazaná na používateľa, request ID, cestu a obsah. Opakované odoslanie rovnakého obsahu rovnakým kľúčom vráti pôvodný výsledok. Zmena obsahu s tým istým kľúčom je odmietnutá. Dvojklik v rozhraní je blokovaný počas odosielania. Pri prerušení siete ostane formulár uzamknutý na opakovanie rovnakého odoslania. Po zatvorení/reštarte prehliadača **najprv overte históriu**, pretože pamäť rozpracovaného formulára sa neuchováva. Nie je podporovaný offline režim ani automatické obnovovanie formulárov po páde prehliadača.

Konzistentná lokálna záloha cez SQLite Backup API:

```sh
python app.py backup --output moja-testovacia-zaloha.sqlite3
```

Príkaz neprepíše existujúci cieľ. Záloha obsahuje účty, relácie, pohyby aj prílohy, preto ju chráňte rovnako ako databázu. Obnovenie testu overíte spustením servera s `--db moja-testovacia-zaloha.sqlite3`. Pre novú oddelenú testovaciu kasu použite nový názov, napr. `python app.py init-demo --db data/iny-test.sqlite3`; pôvodné súbory nemažte počas behu.

## Overenie

```sh
python -m unittest discover -s tests -v
```

Testy používajú skutočný vláknový HTTP server na náhodnom loopback porte, samostatnú dočasnú SQLite databázu a fiktívne účty. Overujú obchodný scenár, roly, súkromie príloh, export, konzistentný prepočet, dvojklik/idempotenciu, ručnú duplicitu druhým používateľom, čiastkové úhrady, oddelené zdroje dokladov, súbeh výdajov aj storien, nemennosť histórie, časové hranice mesiaca, skutočný reštart samostatného procesu a zálohu. Priebeh overenia je v `TEST_REPORT.md`.

## Rozhodnutia pred ostrým pilotom

1. **Identifikovať konkrétnu zásuvku alebo trezor pre každú pokladňu.** Ak ide o oddelený trezor, príjem od zákazníka v predajnej kase ešte nie je príjmom trezoru. Do tohto trezoru sa zaznamená až skutočný presun. Automatické párovanie prevodov a eKasa integrácia nie sú implementované.
2. S účtovníctvom určiť zodpovedného správcu hotovosti, pravidlá odovzdania a fyzických prepočtov, kto smie vykonať výdaj či storno a ako sa vyšetruje rozdiel. Rozdiel sa nemá automaticky dorovnávať.
3. **Overiť, či ENTITY už eviduje tie isté pohyby.** Dohodnúť jeden spôsob účtovania, referencie existujúcich dokladov a postup párovania, aby nevzniklo dvojité účtovanie. Export tejto verzie sa do účtovníctva automaticky neimportuje.
4. Dohodnúť zdrojové kľúče dokladov, kategórie prevodov, úhrady faktúr, čiastočné úhrady a podklady mesačného odovzdania. Nenahrádzať existujúce účtovné alebo daňové doklady týmto interným ID.
5. Pripraviť schválené interné hostingové prostredie, HTTPS, individuálne ostré identity a heslá, bezpečnú správu účtov a ich rušenie, zálohovací a obnovovací plán, dobu uchovávania, prístup k prílohám a správu oprávnení. Testovacie účty a údaje nemigrovať do ostrej kasy.

## Obmedzenia a neoverené oblasti

Žiadne produkčné nasadenie ani verejné publikovanie neprebehlo. Nie je overená právna či účtovná vhodnosť exportu pre firmu, účtovníctvo alebo ENTITY; účtovné a daňové náležitosti musí potvrdiť účtovníctvo. Nie je tu SSO/MFA, zmena hesiel ani deaktivácia účtov cez webové rozhranie, uzávierka období, automatická záloha, antivírus/OCR, šifrovanie databázy na disku, online aktualizácia otvoreného stavu medzi zariadeniami ani prevádzkový monitoring. Stav obnovíte tlačidlom Obnoviť stav. Lokálny beh a integračné testy boli overené na Windows s Pythonom 3.13. Neoverené zostávajú reálne mobilné zariadenia, záťaž s veľkou databázou, bezpečnostný penetračný audit a produkčné nasadenie. Testovacia príloha v automatických testoch je iba fiktívny vzor; ostré doklady sa nepoužili.

Pri návrhu kategórií a referencií poslúžili ako kontext [POHODA – Pokladňa](https://www.stormware.sk/prirucka-pohoda-online/Financie/Pokladna/) a [KROS – Prevod hotovosti](https://podpora.kros.sk/old/faq/prevod-hotovosti). Rozhranie je vlastné; nejde o implementáciu týchto účtovných produktov.
