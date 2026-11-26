# Overenie KBM Pokladňa

## Opätovné nastavenie počiatočného stavu KBM – 26. 11. 2026

Na výslovný pokyn používateľa bola nepoužitá pokladňa KBM vrátená do stavu pred potvrdením počiatočnej sumy. Pred zmenou sa overilo, že obsahuje iba jediný nulový počiatočný zápis, bez následných pohybov, prepočtov a príloh. Úplná záloha je `data/archive/pokladna-pred-otvorenim-kbm-20261126-150813-b1dfe3.sqlite3`. Účty, pridelenia firiem a druhá pokladňa zostali zachované; nemenné triggery sú aktívne. Zmena je zaznamenaná v `access_audit`. Po reštarte bolo v prehliadači pre KBM overené tlačidlo **Nastaviť počiatočný stav**.

## Viac firiem a pokladní – verzia 0.2, 26. 11. 2026

Výsledok: **25 integračných testov, 37,749 sekundy, OK** cez `py -m unittest discover -s tests -v`. Nových osem testov pokrýva oddelené zostatky a počiatočné stavy, viac pokladní tej istej firmy, oddelené prepočty a storná, prílohy a exporty, duplicity, idempotenciu medzi pokladňami, administráciu firiem a účtov, okamžité odobratie prístupu v existujúcej relácii a opakovanú migráciu starej schémy so zachovaním údajov a relácií. Neoprávnený prístup zmenou hlavičky, parametra URL alebo JSON údajov bol odmietnutý.

V prehliadači na pracovnej kópii databázy sa overilo pridanie firmy, ďalšej pokladne, zmena pridelenia zapisovateľovi a prihlásenie zapisovateľa s jedinou pridelenou firmou. Skúšobný príjem 12,34 € sa zobrazil iba v novej pokladni pracovnej kópie. Aktívna databáza tieto skúšobné firmy a zápisy nedostala. Konzola prehliadača bola bez chýb a varovaní. Rozhranie bolo vizuálne skontrolované v šírkach 1440 a 390 px; snímky sú v `.impeccable/review/`. Nezávislá kontrola rozhrania aj dokumentácie odsúhlasila zachovanie existujúceho vizuálneho systému bez materiálnych nedostatkov v rozšírení.

Pôvodná nulová pokladňa a existujúce účty sa zachovajú pod KBM, s.r.o. KBM.digital, s.r.o. má vlastnú novú pokladňu, ktorej počiatočný stav potvrdí správca.

Hlavná lokálna aplikácia na porte 8000 bola aktualizovaná. Pred migráciou vznikla úplná záloha `data/archive/pokladna-pred-firmami-20261126-150005.sqlite3`. Po migrácii: integrita `ok`, dve firmy a dve pokladne, zostatky oboch 0 €, tri pôvodné účty zachované, pôvodné prístupy iba ku KBM, s.r.o. Prihlásenie správcu a sekcia Firmy a prístupy boli overené aj na hlavnej aplikácii. Skúšobný server na porte 8001 bol po kontrole zastavený.

## Kontrola na Windows – 26. 11. 2026

Prostredie: Windows, Python 3.13.16 cez launcher `py`, lokálny HTTP server a prehliadač aplikácie Codex.

Výsledok po opravách: **17 integračných testov, 26,188 sekundy, OK** (`py -m unittest discover -s tests -v`). Testy overili príjmy, výdaje, storno, duplicity, súbeh, roly, prílohy, mesačný export, reštart a zálohu na oddelených dočasných databázach.

Opravené boli neuzatvorené SQLite spojenia pri inicializácii, vytváraní účtov, zálohe a v testoch. Samotný kontextový manažér SQLite spojenie nezatvára; explicitné zatvorenie odstránilo zámky súborov na Windows. Server tiež pred odmietnutím metódy alebo CSRF hlavičky načíta telo požiadavky do limitu 12 MB, aby klient dostal JSON chybu bez resetovania TCP spojenia.

Pôvodná databáza mala integritu `ok`, žiadne porušené cudzie kľúče, tri pohyby a zostatok 645 €. Prihlásenie správcu, história a rozdiel fyzického prepočtu −5 € boli overené v prehliadači na pracovnej kópii.

Na následný výslovný pokyn používateľa bola aktívna pokladňa vyčistená. Zachovali sa tri účty a vytvoril sa nový počiatočný zápis **0 €**; staré pohyby, prílohy a prepočty nie sú v aktívnej evidencii. Úplná záloha pôvodnej databázy je `data/archive/pokladna-pred-vynulovanim-20261126-125410-80c5a7.sqlite3`. Po reštarte a opätovnom prihlásení prehliadač zobrazil **0,00 €** a prázdny prehľad fyzických prepočtov. V zachytenej konzole neboli chyby ani varovania. Stiahnutie ZIP cez prehliadač nebolo dokončené pre chybu nástroja; HTTP export je pokrytý úspešnými integračnými testami.

Nasleduje pôvodná správa z Linuxu; jej údaje opisujú kontrolu z 24. 11. 2026.

Dátum: **24. 11. 2026**. Prostredie: Linux, Python 3.12, SQLite, Chromium. Výlučne fiktívne údaje a individuálne testovacie účty. Aplikácia nebola pripojená na ENTITY ani produkčné doklady.

## Automatické integračné testy

Príkaz: `python -m unittest discover -s tests -v`

Výsledok: **17 testov, 25,254 sekundy, OK**. Vstupom je skutočný lokálny HTTP server, nie priame volanie aplikačných funkcií. Každý test má izolovanú dočasnú databázu. Súbeh používa dve paralelné HTTP požiadavky synchronizované bariérou.

| Kontrola | Overený výsledok |
| --- | --- |
| Počiatočný stav | Správca, fyzické potvrdenie, iba raz; nula povolená; pred otvorením nie sú dovolené pohyby |
| Hlavný scenár | 500 € + 180 € − 35 € = **645 €**; fyzicky 640 € → **−5 €**; kniha ostáva 645 € |
| Faktúra F-100 | 100 € + dve samostatné platby po 40 € = **180 €**; každá má iný hotovostný doklad; upozornenie na faktúru ich neblokuje |
| Ručná duplicita druhým používateľom | Nový request ID, rovnaký zdroj a prvý hotovostný doklad → HTTP 409, konkrétne ID duplicity, zostatok stále 180 € |
| Výslovné rozlíšenie | Krátke/neúplné potvrdenie neprejde; uvedený konkrétny dôvod a ID duplicitných zápisov sa uchovajú pri potvrdení odlišného pohybu |
| Rozsah dokladu | Rovnaké poradové číslo u iného vydavateľa prejde; rozdiely v medzerách a veľkosti písmen nezakryjú zhodný zdroj |
| Idempotencia | Rovnaký obsah a request ID vrátia rovnaké ID pohybu/prepočtu; zmenený obsah s tým istým request ID je odmietnutý |
| Súbežný dvojklik | Dve paralelné identické požiadavky vytvoria jeden pohyb |
| Súbežné výdaje | Z kasy 100 € dva výdaje po 80 €: jeden HTTP 200, druhý 409; konečný stav **20 €** |
| Storno | Nový opačný pohyb, zachovaný originál a autor, väzba v oboch smeroch; dvojité storno a storno storna odmietnuté |
| Súbežné storná | Jeden úspech, druhý konflikt; pôvodný výdaj sa vráti iba raz |
| Záporný zostatok pri storne | Storno už minutého príjmu je odmietnuté |
| Konzistentný fyzický prepočet | Zápis pribudnutý od otvorenia kontroly spôsobí konflikt; starý prepočet sa neuloží; historická kontrola sa nemení po neskoršom pohybe |
| Roly a prílohy | Účtovníctvo nemôže zapisovať/vydávať/stornovať; zapisovateľ neexportuje a stiahne len vlastné prílohy; neprihlásený prílohu nezíska; správca a účtovníctvo ju získajú |
| Mesačný ZIP | Súhrn, pohyby, prepočty a zhodné bajty fiktívnej PDF prílohy; výpočet počiatočného a konečného stavu |
| Hranica mesiaca | 31. 10. 2026 23:30 UTC patrí v Bratislave už do 1. 11.; november začína na 100 € a končí na 140 € |
| Bezpečný CSV text | Dôvody a protistrany začínajúce `=` alebo `@` sú neutralizované pre tabuľkové procesory |
| Dátum bločka | Pôvodný nákup v roku 2020 nemení dnešný deň skutočnej náhrady z kasy |
| Trvalosť | Dva samostatné serverové procesy spustené postupne nad tou istou databázou; po reštarte ostali zostatok, kniha, príloha aj relácia |
| Záloha | SQLite Backup API vytvorilo samostatný súbor so zhodným zostatkom a prílohou |
| Nemennosť | SQLite triggery odmietli UPDATE/DELETE pohybov aj prepočtov |
| Validácia a CSRF | Neplatné/float/boolean sumy, nesprávne kategórie, prílohy a chýbajúce CSRF hlavičky boli odmietnuté bez zmeny stavu |

Syntax JavaScriptu bola skontrolovaná príkazom `node --check static/app.js`. Node nie je potrebný na bežný chod aplikácie.

## Overenie v skutočnom prehliadači

Použitý bol interný spravovaný náhľad a Chromium. Náhľad je kontrolný nástroj, nie verejné alebo firemné nasadenie.

- Prihlásenie správcu zobrazilo **645,00 €**, fyzických **640,00 €** a rozdiel **−5,00 €**.
- Uloženie ďalšieho fyzického prepočtu cez formulár ponechalo knihu na 645 € a doplnilo autora a čas.
- Pri úzkej efektívnej šírke **340 CSS pixelov** prešlo prepínanie knihy/prepočtov, príjem 1 € cez formulár a jeho následné storno s dôvodom. Stav postupne 645 → 646 → 645 €. Pôvodný pohyb aj storno zostali v histórii.
- Namerané `window.innerWidth=340` a `document.documentElement.scrollWidth=337`: nevznikol vodorovný presah. Táto kontrola použila bežný zoom prehliadača, nie emulátor zariadenia ani reálny telefón.
- Zapisovateľ pri ručnom opakovaní už existujúceho dokladu `TEST-P-001` dostal označenie duplicity `KP-000002`, text „Zostatok sa nezmenil“ a formulár pre výslovné rozlíšenie. Zápis bol zrušený a stav ostal 645 €.
- Účtovníctvo videlo prehľad a export, bez tlačidiel príjmu/výdaja/prepočtu. Stiahnutý mesačný ZIP bol otvorený a skontrolovaný: počiatočný stav 0 €, konečný 645 €, päť pohybov vrátane počiatočného stavu a dvoch vyrovnávajúcich sa UI testovacích pohybov.
- Desktopové rozhranie bolo vizuálne skontrolované. Interný náhľad bol po overení zastavený. V zdrojovom balíku nie sú databáza, relácie, stiahnuté exporty ani screenshoty.

## Overenie doručovaného balíka

Zdrojový ZIP sa rozbalil do nového dočasného priečinka. Presný postup z README (`init-demo --sample`, potom `serve`) úspešne vytvoril čistú kasu. HTTP prihlásenie a prehľad potvrdili 645 € evidovaných, 640 € fyzických a rozdiel −5 €. Žiadne súbory mimo balíka ani nainštalované balíky tretích strán neboli potrebné.

## Predpoklady a hranice overenia

Rola zapisovateľa má oprávnenie na skutočný výdaj, správca navyše na storno a úvodný stav. Rozlišujeme faktúru, zdroj dokladu a jednotlivý hotovostný doklad. Predpokladáme jednu fyzickú zásuvku alebo trezor, EUR a transakcie zaznamenávané pri reálnom presune hotovosti. Zdroj dokladu treba uvádzať konzistentne. Neúplné či odlišne zadané referencie nemôžu spoľahlivo odhaliť všetky ručné duplicity.

Nie sú overené reálne telefóny, iOS/Android prehliadače, Windows, produkčná záťaž, HTTPS hosting, obnova zo zálohy po havárii stroja, právna/účtovná vhodnosť exportu, ENTITY ani penetračný audit. Prerušenie siete v prehliadači nebolo umelo vyvolané; serverová opakovateľnosť bola preukázaná HTTP testami. Pri neurčitom výsledku klient drží rovnaký obsah a request ID na opakovanie; po reštarte prehliadača treba skontrolovať históriu. PDF test overuje uchovanie, oprávnenia a export bajtov, nie antivírusovú kontrolu alebo PDF parser. Podmienky ostrého pilotu a rozhodnutie zásuvka/trezor sú v README.md.
