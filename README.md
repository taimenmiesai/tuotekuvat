# tuotekuvat

Tuotekuvien hakupalvelun prototyyppi. Skripti lukee tuotelistan, hakee jokaiselle
tuotteelle kuvia EAN-koodin, tuotenimen tai valmistajan mallinumeron perusteella,
muuntaa ne JPG:ksi ja tallentaa ne tuotemerkeittäin nimillä `ean_1.jpg`, `ean_2.jpg` jne.
Valinnaisesti kuvat ladataan Google Driveen.

## Käyttö

```bash
pip install requests pillow imagehash
python tuotekuvat.py esimerkki.csv --out kuvat --max 5
```

Tulos:

```
kuvat/
  Fazer/6411401015090_1.jpg
  Sony/4548736132597_1.jpg
  Sony/4548736132597_2.jpg
  raportti.csv
```

Tuotteet ilman valmistajaa menevät kansioon `Muut`. Jos EAN puuttuu, tiedostonimenä
käytetään mallinumeroa.

## Syöte

CSV-tiedosto, sarakkeet `ean`, `nimi`, `valmistaja`, `mallinumero`, `toimittaja`.
Vain EAN on käytännössä pakollinen; sen tarkistusnumero validoidaan.

## Hakulähteet järjestyksessä

1. **Toimittajan kuvapankki**: täytä `SUPPLIER_BANKS` skriptin alussa niille toimittajille,
   joilla kuvapankki on. Ei vaadi API-avainta.
2. **Open Food Facts**: elintarvikkeet ja kosmetiikka, ei API-avainta. Kuvat CC BY-SA.
3. **Brave-kuvahaku**: valinnainen, vaatii ympäristömuuttujan `BRAVE_API_KEY`.

## Kuvankäsittely

- Hylätään alle 500 × 500 px ja rikkinäiset kuvat
- Duplikaatit poistetaan (`imagehash`, valinnainen)
- PNG/WebP/AVIF muunnetaan JPG:ksi, läpinäkyvä tausta valkoiseksi, laatu 90
- Paras kuva ensin: `ean_1.jpg` on yleensä pääkuva

## Google Drive

```bash
pip install google-api-python-client google-auth
python tuotekuvat.py tuotteet.csv --drive-folder <kansion-id> --credentials palvelutili.json
```

Skripti luo tuotemerkkikansiot Driven pääkansion alle ja päivittää samannimiset
tiedostot uudeksi versioksi. Jokaisen tiedoston kuvaukseen tallennetaan lähde-URL
ja lisenssitila.

## Käyttöoikeudet

Kuvahaun tulokset kuuluvat sivustojen omistajille. Ne merkitään raporttiin tilalla
*tarkistettava*, eikä niitä tule käyttää verkkokaupassa ilman lupaa.
