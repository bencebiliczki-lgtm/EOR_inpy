# Biztonsági modell

A mérési perzisztencia korlátozott várólistát használ. Kritikus sorszint,
írószálhiba vagy sikertelen SQLite-tranzakció nem eredményezhet csendes
adatvesztést: explicit hibaként jut vissza a futásfelügyelethez, kezelői
figyelmeztetést és biztonságos mérésleállítást igényel. A NAS kiesése önmagában nem
biztonsági hiba, mert a mérés elsődlegesen a helyi `project.sqlite` fájlba ír.

## Felügyelt pumpaindítás

A mérésindítás nem kerülheti meg a pumpák külön fizikai engedélyezését: a kezelőnek
mindkét kezdőnyomást, a két külön hardveres pumpanyomás-határt és a két indítási
térfogatáramot tartalmazó pumpaterv
megjelenítése után explicit, alapértelmezetten elutasított gombos indítási
megerősítést kell adnia. Begépelendő parancsszöveg nincs. Már a bevitelkor
teljesülnie kell a tervezett köpeny–besajtoló nyomástöbbletnek. A köpenypumpa állandó áramú
nyomásfelépítési szakaszában kizárólag a minimális köpeny–besajtolás
nyomáskülönbség ellenőrzése van függőben; a besajtolópumpa ekkor még nem futhat.
Nyomás-adatminőségi hiba, kapcsolatvesztés, nem véges adat vagy bármely nyomáshatár
túllépése azonnal megszakítja az indítást. A cél-nyomásnál a köpenypumpa STOP után
állandó nyomástartásra vált. A szükséges nyomástöbblet nélkül a besajtolópumpa nem
kaphat `RUN` parancsot. Sikeres `RUN` után a nyomástöbblet folyamatos safety
interlock: elvesztése azonnal leállítja a BES-t, amely csak a hiszterézissel
megnövelt visszaállási küszöbnél indulhat újra. A pumpánkénti nyomáshatárok, adatminőség-, kapcsolat-,
vonali- és differenciálnyomás-védelmek változatlanul aktívak. A mérési
adatrögzítés csak mindkét friss, `GOOD` minőségű kezdőnyomás és a biztonságos
nyomáskülönbség egyidejű teljesülése után indulhat. A célnyomás elérésének nincs
időkorlátja; a kommunikációs és konkrét parancs-timeoutok megmaradnak.

A `FLOW` és `VOLA` lassú kijelzési mezők külön frissességet kapnak. Ezek önálló
elavulása nem írhatja felül a friss pumpanyomás biztonsági minőségét; a rendszer
ilyenkor mezőszintű adatminőségi hibát jelez, miközben a publikus kapcsolat
`CONNECTED` marad. A pumpanyomás elavulása továbbra is biztonsági interlock.
Szünethiba esetén a felügyelet közvetlenül meghívja a
szelepaktuátor safe-state műveletét és nullázza a belső vezérlőkimenetet.

## Alapelv

A rendszer magas nyomáson működik, ezért a szoftver hibája nem eredményezhet korlátlan vezérlőkimenetet. A fizikai nyomáshatárok, relief megoldások és vészleállítás elsődlegesek; a szoftver kiegészítő védelmi réteg.

A fizikai hardver és az NI analóg szelepkimenet külön engedélyt használ. A
hardvermód kezelői megerősítésének kell megelőznie az NI-kimenet
engedélyezését, és mindkettőnek meg kell lennie a hardverkapcsolódás és a mérés
indítása előtt. Az NI `set_safe_state()` visszavonja a kimeneti engedélyt; a
felső szint ilyenkor a hardvermód-engedélyt is érvényteleníti, ezért fél-
engedélyezett `READY` állapotból nem indulhat új mérés.

A telemetria minőségromlásához tartozó safety esemény kódja a UI riasztásában
és a diagnosztikai naplóban azonos. A reteszelt hibaút a
`INJECTION_STOP_JACKET_HOLD` stratégiát használja: a BES STOP és az NI szelep
safe-state önálló `SAFETY_ACTION` eseményt és `OK` vagy `FAILED` eredményt kap,
a KÖP nem kap szoftveres STOP-ot. Egy részlépés hibája nem akadályozhatja meg
a többi biztonsági művelet megkísérlését.

## Minimális interlockok

- konfigurált maximális pumpanyomás túllépése;
- differenciálnyomás `Y` határának elérése;
- szenzorjel tartományon kívül, nem szám vagy elavult adat;
- pumpa-, NI- vagy vezérlési kommunikáció elvesztése;
- vezérlési ciklus határidejének túllépése;
- kézi vészleállítás.

## Hibaállapot

Alkalmazási, kommunikációs, adatminőségi, watchdog- vagy nyomásinterlock-hibánál
a BES leáll, a szelep a konfigurált safe-state-be kerül, a KÖP pedig autonóm
nyomástartásban marad. A KÖP kizárólag a pumpába írt `MAXPRESS` határ és a saját
belső túlnyomásvédelme alapján áll le; az alkalmazás ilyen hibánál nem küld neki
STOP-ot. A normál kezelői teljes leállítás és a **MINDKÉT PUMPA STOP** parancs
továbbra is mindkét pumpát leállítja. A szelep pontos fizikai safe-state értékét
helyszíni kockázatelemzéssel kell validálni.

## Reteszelés és visszaállítás

- Vészállapot után az automatikus újraindítás tilos.
- A hibát naplózni kell a kiváltó adatokkal.
- Újraindítás csak megszűnt ok, kezelői riasztásbezárás és friss
  előfeltétel-ellenőrzés után lehetséges.
- A konfiguráció változtatása ne törölje automatikusan az aktív hibát.

A mérés szüneteltetése nem biztonsági leállítás. A PID és a mérési adatmentés
szünetel, az utolsó kimenet változatlan marad, de a teljes pumpa-, NI-,
adatminőség- és nyomásfelügyelet a vezérlési ciklus időzítésével tovább fut.
Bármely interlock a szünetből is ugyanarra a kritikus safe-state útvonalra kerül.

Kritikus hardverhibánál a safe-state után a kapcsolat megtartása tilos: minden
pumpaworkert le kell állítani és minden soros/DAQ erőforrást best-effort módon
fel kell szabadítani. A rendszer nem kapcsolódhat vissza automatikusan; konkrét
hibaüzenet és az Eszközbeállítások kezelői kapcsolatpróbája szükséges. Egy
egyszerű, mérésindítás előtti validációs hiba ezzel szemben nem indokol
portbontást.

A fizikai pumpaadapter a safe-state `STOP` kérést élvezérelten reteszeli. Egy
hibaeseményben pumpánként legfeljebb egy `STOP` kerül a soros vonalra akkor is, ha
a pumpa `PROBLEM=LOCAL MODE` választ ad vagy több felügyeleti réteg ugyanazt a
safe-state-et kéri. A cache szerint már `STOP LOCAL` pumpára a safe-state nem küld
új STOP-ot; ez érvényes, álló, de távolról nem vezérelhető állapot. Új STOP csak
sikeres biztonsági hibatörlés, REMOTE módba lépés
vagy új pumpafutás után engedélyezett. Ez a parancsismétlést korlátozza, a fizikai
vészleállítás és a pumpa saját védelmei továbbra is elsődlegesek.

A prototípus `SafetyMonitor` komponense reteszeli az észlelt hibákat. A retesz csak
kezelői riasztásbezárással és egy frissen beolvasott, aktuálisan biztonságos
mérési pillanatkép ismételt kiértékelése után oldható. Veszélyes friss adatnál a
bezárás elutasított, a retesz és a riasztássáv változatlan marad. A nem véges
(`NaN`, pozitív vagy negatív végtelen)
mérési érték, a kézi vészleállítás és a vezérlési határidő túllépése reteszelt
hibát vált ki.

## Manuális biztonsági profil

A Developer manuális vezérlés nem készít teljes mérési pillanatképet minden
parancshoz. Pumpa-RUN előtt csak a kiválasztott, hozzáadott pumpa kapcsolatát,
véges nyomás-/áramlás-/térfogatadatát és a hozzá tartozó pumpanyomás-határt ellenőrzi.
A manuális szelepírás a megerősítés mellett a véges 0–100%-os tartományt és
az NI kimenet hardverengedélyét ellenőrzi. Nem hozzáadott vonali vagy
differenciálnyomás-bemenet nem generál manuális reteszt. A STOP, STOP ALL és
safe-state parancsok elsőbbsége, valamint a kapcsolatvesztés véges felismerési ideje
nem lazítható.

A vezetett funkcionális teszt csak HARDVER + READY állapotban, leállított normál
runtime, álló pumpák, aktuális sikeres kapcsolatpróba, aktív/reteszelt hiba nélküli
állapot és teljes kezelői ellenőrzőlista mellett indulhat. Megszakítás, ablakbezárás
és kivétel letiltja az új parancsokat, minden pumpán STOP-ot és SAFE AO-jelet kér.

A PID nyomásszűrése csak a szabályozási ágra hat. Az NI vonali és
differenciálnyomás kemény maximum-interlockja az EMA előtti, mediánból kalibrált
nyers nyomást értékeli, ezért a szűrés késleltetése nem takarhat el veszélyes
túllépést. A szűrt érték a PID, kijelzés és grafikon bemenete. A túl gyakori
irányváltás `VALVE_OSCILLATION`
runtime hibát és reteszelt safe-state útvonalat vált ki.

A szelep fizikai skálája `0% = zárt`, `100% = nyitott`; a nagyobb nyitás
csökkenti a besajtolási nyomást. Emiatt az alkalmazás alapértelmezett PID
hatásiránya `REVERSE`. A korábban tárolt `DIRECT` alapértéket a beállításmigráció
egyszer `REVERSE` értékre állítja, miközben a névvel mentett PID-profilokat nem
módosítja. A kalibrációs végpontokat ezzel együtt nem szabad megfordítani.

A konfigurált (alapértelmezetten 20 baros) köpeny–besajtolási különbség
csak az indítási felfutás feltétele.
A mérési ciklusban az, hogy a besajtolónyomás magasabb a köpenynyomásnál, nem
reteszelt hiba és nem kér safe-state-et. A mérés előtti ellenőrzés ezt a
nyomáskülönbség részeként figyelmeztetésként jelzi. Futás közben a dashboard
nyomáskülönbség-kijelzője sárga figyelmeztető állapotot mutat, de nem jelenít meg
hibaüzenetet és nem állítja le a mérést.

## Kötelező tesztek

Minden interlockhoz tartozzon határérték alatti, pontosan határértékű, határérték feletti, hibás adat és kapcsolatvesztési teszt. Biztonsági teszt hibája blokkolja a kiadást.
## Kapcsolat és erőforrás-tulajdon

Egy fizikai COM-portnak egyszerre egy tulajdonosa lehet. Ha egy pumpaworker
nem áll le a beállított leállítási időhatáron belül, a worker és a port
foglaltként marad; az alkalmazás nem indíthat rá második workert. Kapcsolódási
hiba esetén minden már létrehozott erőforrást le kell zárni, de egy lezárási
hiba nem akadályozhatja meg a többi eszköz biztonságos leállításának
megkísérlését.
