import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

import watch
from watch import Listing, match, parse_alio, parse_aruodas, parse_domoplius, parse_skelbiu


def listing(title="Parduodamas garažas", price=20_000, area=20.0, site="aruodas", location=""):
    return Listing(site, "1", "https://example.lt/1", title, price, area, location)


class MatchTest(unittest.TestCase):
    def test_explicit_capacity_after_a_slug_or_with_adjective(self):
        for title in ["garazas 2 iem automobiliams", "Garažas dviem lengviesiems automobiliams"]:
            with self.subTest(title=title):
                self.assertIsNotNone(match(listing(title)))

    def test_connection_to_storage_is_not_two_spots(self):
        self.assertIsNone(match(listing("Garažas sujungtas su sandėliuku")))
        self.assertIsNotNone(match(listing("Sujungti garažai")))

    def test_two_spots_by_words(self):
        for title in ["Dvigubas garažas", "parduodami du garazai", "2 sujungti garažai", "Parduodu sujungtus garažus",
                      "Garažas 2 automobiliams", "abieju garazu bendras plotas", "Dviem mašinoms"]:
            self.assertIn("2+ spots", match(listing(title)) or "", title)

    def test_two_spots_by_area(self):
        self.assertIn("probably", match(listing(area=36)))
        self.assertTrue(match(listing(area=70.00096553055904)).startswith("70 m²"))  # price / €/m² estimate
        self.assertIsNone(match(listing(area=21)))
        self.assertIsNone(match(listing(area=None)))

    def test_single_garage_words_do_not_match(self):
        for title in ["Garažas su 2 aukštais lubomis", "Garažas, 2 min. iki jūros", "Dviejų aukštų garažas",
                      "garazai klaipedoje parduodamas murinis garazas"]:  # aruodas category prefix is plural
            self.assertIsNone(match(listing(title)), title)

    def test_price_bounds(self):
        self.assertIsNotNone(match(listing("dvigubas", price=25_000)))
        self.assertIsNone(match(listing("dvigubas", price=25_001)))
        self.assertIsNone(match(listing("dvigubas", price=280)))  # monthly rent
        self.assertIsNone(match(listing("dvigubas", price=None)))

    def test_two_spots_colloquial_forms(self):
        for title in ["Garažas dviems automobiliams", "Talpa dviejų automobilių", "Dviejų vietų garažas",
                      "Garažas 2-iem automobiliams", "Parduodami keturi garažai",
                      "garazai klaipedoje parduodami garazai salia"]:  # aruodas slug, "2" stripped
            self.assertIn("2+ spots", match(listing(title)) or "", title)

    def test_wanted_ads_skipped(self):
        self.assertIsNone(match(listing("Perku dvigubą garažą")))
        self.assertIsNone(match(listing("Perkame dvigubą garažą")))
        self.assertIsNone(match(listing("Ieškome garažo dviem automobiliams")))
        self.assertIsNotNone(match(listing("dvigubas garazas smelteje perkelos g")))  # street, not "perku"

    def test_parking_spaces_skipped(self):
        for title in ["Parduodami 2 parkingai 25 kv. m.", "Dvi parkavimo vietos", "2 vietos požeminėje aikštelėje",
                      "Automobilių stovėjimo vietos 2 automobiliams"]:
            self.assertIsNone(match(listing(title, area=36)), title)
        parking = Listing("aruodas", "1", "u", "dvigubas", 20_000, 36.0, kind="Požeminis")
        self.assertIsNone(match(parking))
        garage = Listing("alio", "1", "u", "Parduodu Garažą Prie Lidl Aikštelės", 8950, 38.0, "Klaipėda", "38 m² · Mūrinis")
        self.assertIsNotNone(match(garage))

    def test_rent_only_skipped(self):
        self.assertIsNone(match(listing("nuomojama kv m automobiliu stovejimo", price=3000, area=2162)))
        self.assertIsNotNone(match(listing("nuomojamas/parduodamas sujungtas dvigubas", price=20_000)))

    def test_skelbiu_needs_area_location(self):
        self.assertIsNotNone(match(listing("dvigubas", site="skelbiu", location="Klaipėda, Upelio g., prieš 1 d.")))
        self.assertIsNotNone(match(listing("dvigubas", site="skelbiu", location="Klaipėdos r., Gargždų m.")))
        self.assertIsNotNone(match(listing("dvigubas", site="skelbiu", location="Kretinga, Vilniaus g.")))
        self.assertIsNone(match(listing("dvigubas", site="skelbiu", location="Panevėžys, Klaipėdos, Ateities g.")))

    def test_alio_padding_from_other_towns_skipped(self):
        self.assertIsNone(match(listing("Garažas", area=38, site="alio", location="Plungės r. sav.,  Plungė")))
        self.assertIsNotNone(match(listing("Garažas", area=38, site="alio", location="Klaipėdos r. sav.")))


class ParserTest(unittest.TestCase):
    def test_domoplius_split_currency_markup(self):
        html = """<article data-testid="listing-card"><a data-testid="listing-link"
          href="/skelbimai/parduodamas-garazas-klaipedoje-8702080.html">
          <p>21 000 <span>€</span></p><p>35 m²</p></a></article>"""
        [garage] = parse_domoplius(html)
        self.assertEqual(garage.price, 21000)
        self.assertIsNotNone(match(garage))

    def test_skelbiu_card_without_info_does_not_discard_other_cards(self):
        html = """<a class="standard-list-item" data-item-id="1"></a>
          <a href="/skelbimai/garazas-2.html" class="standard-list-item" data-item-id="2">
          <div class="collapsed-info"><div class="title">Dvigubas garažas</div>
          <div class="price-item">20 000 €</div><div class="second-line">Klaipėda</div></div></a>"""
        [garage] = parse_skelbiu(html)
        self.assertEqual(garage.id, "2")
        self.assertIsNotNone(match(garage))

    def test_inferred_area_keeps_full_precision_for_matching(self):
        garage = listing(price=14980, area=watch.area_from_price(14980, "500 €/m²"))
        self.assertIsNone(match(garage))

    def test_inferred_area_with_decimal_point(self):
        self.assertAlmostEqual(watch.area_from_price(21000, "600.00 €/m²"), 35)

    def test_aruodas(self):
        html = """<div class="list-row-v2 object-row selgarage" data-uid="13-84828"><div class="list-adress-v2">
          <h3><a href="https://www.aruodas.lt/garazai-klaipedoje-misko-mikrorajone-kastonu-g-parduodami-du-garazai-v-13-84828/?search_pos=7">
          Miškas<br><strong>Kaštonų g.</strong></a></h3></div>
          <div data-param-label="Plotas"><span>36 m²</span></div><div data-param-label="Tipas"><span>Mūrinis</span></div>
          <span class="list-item-price-v2">28 000 €</span></div>"""
        [l] = parse_aruodas(html)
        self.assertEqual((l.id, l.price, l.area, l.kind), ("13-84828", 28000, 36.0, "Mūrinis"))
        self.assertEqual(l.url, "https://www.aruodas.lt/garazai-klaipedoje-misko-mikrorajone-kastonu-g-parduodami-du-garazai-v-13-84828/")
        self.assertTrue(l.title.endswith("parduodami du garazai v"))

    def test_alio(self):
        html = """<a href="https://www.alio.lt/skelbimai/garazas/ID69887185.html" data-ad-id="69887185" class="result">
          <div class="a-d_name_val">Garažas Klaipėda, Debreceno g.</div><div class="compact_line">17.74 m² · Mūrinis</div>
          <div class="ah-location">Klaipėda</div><span class="main_price">22 000 €</span><span class="price_sub">(1 240 €/m²)</span></a>"""
        [l] = parse_alio(html)
        self.assertEqual((l.id, l.price, l.area, l.location), ("69887185", 22000, 17.74, "Klaipėda"))

    def test_domoplius(self):
        html = """<article data-testid="listing-card"><a data-testid="listing-link"
          href="/skelbimai/parduodamas-garazas-klaipedoje-baltijos-dubysos-g-8702080.html">
          <p>25 000 €</p><p>737 €/m²</p><p>33.9 m²</p><p>Požeminis</p><p>Klaipėda, Baltijos</p></a></article>"""
        [l] = parse_domoplius(html)
        self.assertEqual((l.id, l.price, l.area), ("8702080", 25000, 33.9))
        self.assertIsNone(match(l))  # underground parking
        self.assertEqual(l.title, "parduodamas garazas klaipedoje baltijos dubysos g")

    def test_domoplius_area_with_note(self):  # live card: '17 m² | Po daugiabučiu namu'
        html = """<article data-testid="listing-card"><a data-testid="listing-link"
          href="/skelbimai/parduodamas-garazas-klaipedoje-varpuose-taikos-pr-7706413.html">
          <p>10\xa0000\xa0€</p><p>588 €/m²</p><p>42 m² | Po daugiabučiu namu</p></a></article>"""
        [l] = parse_domoplius(html)
        self.assertEqual((l.price, l.area), (10000, 42.0))

    def test_skelbiu(self):
        html = """<a href="/skelbimai/garazai-88704794.html" class="standard-list-item" data-item-id="88704794">
          <div class="collapsed-info"><div class="title">Parduodami 2 sujungti garazai</div>
          <div class="price-item">36 000 € <span>(1 028,57 €/m²)</span></div>
          <div class="second-line">Vilnius, Vilkpėdė, prieš 1 val.</div></div></a>"""
        [l] = parse_skelbiu(html)
        self.assertEqual((l.id, l.price), ("88704794", 36000))
        self.assertAlmostEqual(l.area, 35.0, places=3)
        self.assertEqual(l.url, "https://www.skelbiu.lt/skelbimai/garazai-88704794.html")


class FeaturesTest(unittest.TestCase):
    def test_pit_and_electricity(self):
        self.assertEqual(watch.features(listing("Tvarkingas garažas su duobe, yra elektra")), "duobė ✅ · elektra ✅")
        self.assertEqual(watch.features(listing("Garažas, trifazė srovė")), "duobė ❔ · elektra ✅")
        self.assertEqual(watch.features(Listing("aruodas", "1", "u", "garazai klaipedoje", 1, 1, kind="Mūrinis Duobė")),
                         "duobė ✅ · elektra ❔")
        self.assertEqual(watch.features(listing("Parduodamas garažas")), "duobė ❔ · elektra ❔")

    def test_alert_shows_features(self):
        with mock.patch("watch.requests.post") as post:
            post.return_value.status_code = 204
            watch.notify("https://x", listing("Dvigubas garažas su duobe"), "x")
        fields = post.call_args.kwargs["json"]["embeds"][0]["fields"]
        self.assertIn("duobė ✅", next(f["value"] for f in fields if f["name"] == "Darbui"))


OLD = {"date": "2020-01-01", "price": 20_000}


class SeenTest(unittest.TestCase):
    def test_invalid_seen_shape_fails_before_fetching(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen_file = Path(tmp, "seen.json")
            for content in ('[]', '{"aruodas:1": null}', '{', '{"aruodas:1": "2020-01-01"}',
                            '{"aruodas:1": {"date": "2020-01-01", "price": "20000"}}'):
                with self.subTest(content=content):
                    seen_file.write_text(content)
                    with mock.patch.object(watch, "SEEN_FILE", seen_file), \
                            mock.patch.object(watch, "fetch_site", return_value=([], [])) as fetch, \
                            mock.patch("sys.argv", ["watch.py", "--dry-run"]), self.assertRaises(SystemExit) as exc:
                        watch.main()
                    self.assertIn("Invalid seen.json", str(exc.exception))
                    fetch.assert_not_called()
                    self.assertEqual(seen_file.read_text(), content)

    def test_failed_write_preserves_previous_seen_file(self):
        original_write = Path.write_text

        def partial_write(path, data):
            original_write(path, "{")
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as tmp:
            seen_file = Path(tmp, "seen.json")
            seen_file.write_text(json.dumps({"aruodas:1": OLD}))
            with mock.patch.object(watch, "SEEN_FILE", seen_file), \
                    mock.patch.object(watch, "fetch_site", lambda site, urls: ([], [])), \
                    mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://x"}), \
                    mock.patch("sys.argv", ["watch.py"]), \
                    mock.patch.object(Path, "write_text", partial_write), self.assertRaises(OSError):
                watch.main()
            self.assertEqual(json.loads(seen_file.read_text()), {"aruodas:1": OLD})

    def test_listing_still_online_does_not_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen_file = Path(tmp, "seen.json")
            seen_file.write_text(json.dumps({"aruodas:1": OLD, "aruodas:gone": OLD}))
            with mock.patch.object(watch, "SEEN_FILE", seen_file), \
                    mock.patch.object(watch, "fetch_site", lambda site, urls: ([listing()], [])), \
                    mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://x"}), \
                    mock.patch("sys.argv", ["watch.py"]), self.assertRaises(SystemExit):
                watch.main()
            self.assertEqual(list(json.loads(seen_file.read_text())), ["aruodas:1"])  # refreshed, gone one pruned


class DetailsTest(unittest.TestCase):
    def test_parse_skelbiu(self):
        html = """<div class="details-grid"><div class="details-row">Plotas, m²: 36 m²</div>
          <div class="details-row">Telpa automob.: 2</div></div>
          <div class="description">Viename jų įrengta duobė. Garažai apšiltinti, yra elektra.</div>
          <div class="similar"><div class="description">kitas skelbimas</div></div>"""
        cars, details = watch.parse_details("skelbiu", html)
        self.assertEqual(cars, 2)
        self.assertIn("duobė", details)
        self.assertNotIn("kitas skelbimas", details)  # only the first description block: the ad's own

    def test_parse_domoplius(self):
        html = """<div class="property-specifications"><ul><li>Plotas 42</li>
          <li>Automobilių skaičius viduje 1</li></ul></div>
          <p class="line-clamp-6 whitespace-pre-line">Garažo plotas – 22 kv. m. Rūsys su duobe – 22 kv. m.</p>"""
        self.assertEqual(watch.parse_details("domoplius", html)[0], 1)

    def test_parse_alio(self):
        html = """<section class="av2-facts"><dl class="av2-facts__grid"><div class="av2-fact">Garažo plotas 18 m²</div>
          <div class="av2-fact">Automobilių vietų skaičius 2</div></dl></section>
          <div id="av2-desc"><div class="av2-desc__line">Įvestas trifazis elektros įvadas.</div></div>"""
        cars, details = watch.parse_details("alio", html)
        self.assertEqual(cars, 2)
        with_details = Listing("alio", "1", "u", "Garažas", 1, 1, details=details)
        self.assertEqual(watch.features(with_details), "duobė ❔ · elektra ✅")  # from the description

    def test_no_car_field_is_none(self):
        self.assertIsNone(watch.parse_details("skelbiu", '<div class="description">Garažas.</div>')[0])

    def test_changed_layout_is_an_error(self):
        with self.assertRaises(ValueError):
            watch.parse_details("alio", "<html><body>naujas dizainas</body></html>")

    def test_recheck(self):
        area_reason = "42 m², probably fits 2 cars, check"
        self.assertEqual(watch.recheck(area_reason, 2, ""), "seller says it fits 2 cars")
        self.assertIsNone(watch.recheck(area_reason, 1, "Rūsys su duobe"))  # the Laukininkai garage
        self.assertEqual(watch.recheck(area_reason, 1, "telpa du automobiliai"), "2+ spots mentioned in the ad")
        self.assertEqual(watch.recheck(area_reason, None, "dvigubas garažas"), "2+ spots mentioned in the ad")
        self.assertEqual(watch.recheck(area_reason, None, "tvarkingas"), area_reason)
        self.assertEqual(watch.recheck("2+ spots mentioned in the ad", None, ""), "2+ spots mentioned in the ad")

    def run_main(self, seen, online, ad_html):
        with tempfile.TemporaryDirectory() as tmp:
            seen_file = Path(tmp, "seen.json")
            seen_file.write_text(json.dumps(seen))
            with mock.patch.object(watch, "SEEN_FILE", seen_file), \
                    mock.patch.object(watch, "fetch_site", lambda site, urls: ([online] if site == "alio" else [], [])), \
                    mock.patch.object(watch.time, "sleep"), \
                    mock.patch("watch.requests.get") as get, mock.patch("watch.requests.post") as post, \
                    mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://x"}), \
                    mock.patch("sys.argv", ["watch.py"]), self.assertRaises(SystemExit):
                get.return_value.text = ad_html
                post.return_value.status_code = 204
                watch.main()
            return json.loads(seen_file.read_text()), post.call_args_list, get.call_count

    ONE_CAR = '<section class="av2-facts">Automobilių vietų skaičius 1</section><div id="av2-desc">Garažas</div>'
    BIG = Listing("alio", "7", "https://alio/7", "Garažas", 20_000, 42.0, "Klaipėda")

    def test_one_car_ad_not_sent_and_remembered(self):
        saved, posts, _ = self.run_main({}, self.BIG, self.ONE_CAR)
        self.assertEqual(posts, [])
        self.assertEqual(saved["alio:7"]["skipped"], "fits 1 car")

    def test_remembered_one_car_ad_not_read_again_nor_drop_alerted(self):
        cheaper = Listing("alio", "7", "https://alio/7", "Garažas", 15_000, 42.0, "Klaipėda")
        seen = {"alio:7": {"date": "2020-01-01", "price": 20_000, "skipped": "fits 1 car"}}
        saved, posts, reads = self.run_main(seen, cheaper, self.ONE_CAR)
        self.assertEqual((posts, reads), ([], 0))
        self.assertEqual(saved["alio:7"]["price"], 20_000)

    def test_ad_page_error_still_sends(self):
        saved, posts, _ = self.run_main({}, self.BIG, "<html>naujas dizainas</html>")
        self.assertEqual(len(posts), 1)
        self.assertNotIn("skipped", saved["alio:7"])


class SitesOptionTest(unittest.TestCase):
    def test_only_chosen_sites_and_own_seen_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            default_seen, local_seen = Path(tmp, "seen.json"), Path(tmp, "seen-local.json")
            fetched = []
            with mock.patch.object(watch, "SEEN_FILE", default_seen), \
                    mock.patch.object(watch, "fetch_site", lambda site, urls: fetched.append(site) or ([], [])), \
                    mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://x"}), \
                    mock.patch("sys.argv", ["watch.py", "--sites", "alio,skelbiu", "--seen", str(local_seen)]), \
                    self.assertRaises(SystemExit):
                watch.main()
            self.assertEqual(sorted(fetched), ["alio", "skelbiu"])
            self.assertTrue(local_seen.exists())
            self.assertFalse(default_seen.exists())

    def test_unknown_site_rejected_before_fetching(self):
        with mock.patch.object(watch, "fetch_site") as fetch, mock.patch("sys.stderr"), \
                mock.patch("sys.argv", ["watch.py", "--dry-run", "--sites", "aruodas,skelbu"]), \
                self.assertRaises(SystemExit):
            watch.main()
        fetch.assert_not_called()


class PriceDropTest(unittest.TestCase):
    def run_with(self, seen, current_price):
        """Run main() once with one listing online at current_price; return (saved seen.json, Discord payloads)."""
        with tempfile.TemporaryDirectory() as tmp:
            seen_file = Path(tmp, "seen.json")
            seen_file.write_text(json.dumps(seen))
            online = listing("Parduodamas garažas", price=current_price)
            with mock.patch.object(watch, "SEEN_FILE", seen_file), \
                    mock.patch.object(watch, "fetch_site", lambda site, urls: ([online], [])), \
                    mock.patch.object(watch.time, "sleep"), \
                    mock.patch("watch.requests.post") as post, \
                    mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://x"}), \
                    mock.patch("sys.argv", ["watch.py"]), self.assertRaises(SystemExit):
                post.return_value.status_code = 204
                watch.main()
            return json.loads(seen_file.read_text()), [c.kwargs["json"] for c in post.call_args_list]

    def test_drop_is_alerted_once_and_saved(self):
        saved, posts = self.run_with({"aruodas:1": OLD}, 18_500)
        self.assertEqual(len(posts), 1)  # 4 sites return the same listing; it must be sent once
        embed = posts[0]["embeds"][0]
        self.assertTrue(embed["title"].startswith("📉 Kaina sumažėjo"))
        self.assertEqual(embed["fields"][0]["value"], "~~20 000 €~~ → 18 500 €")
        self.assertIn("1 500 € (8%)", embed["fields"][-1]["value"])
        self.assertEqual(saved["aruodas:1"]["price"], 18_500)

    def test_rise_is_saved_without_alert(self):
        saved, posts = self.run_with({"aruodas:1": OLD}, 22_000)
        self.assertEqual((posts, saved["aruodas:1"]["price"]), ([], 22_000))

    def test_implausible_drop_ignored(self):  # e.g. the ad was switched to monthly rent
        saved, posts = self.run_with({"aruodas:1": OLD}, 150)
        self.assertEqual((posts, saved["aruodas:1"]["price"]), ([], 20_000))

    def test_same_price_no_alert(self):
        self.assertEqual(self.run_with({"aruodas:1": OLD}, 20_000)[1], [])


class FailureTest(unittest.TestCase):
    def test_missing_prices_on_one_page_are_reported(self):
        with mock.patch.dict(watch.PARSERS, {"alio": mock.Mock(side_effect=[
                [listing(price=None)], [listing()]])}), mock.patch("watch.requests.get"), \
                mock.patch("watch.time.sleep"):
            listings, errors = watch.fetch_site("alio", ["broken", "working"])
        self.assertEqual(len(listings), 2)
        self.assertTrue(any("broken" in error and "price" in error for error in errors))

    def test_discord_redirect_is_not_success(self):
        response = requests.Response()
        response.status_code = 302
        with mock.patch("watch.requests.post", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "Discord webhook failed: 302"):
                watch.notify("https://x", listing(), "x")

    def test_prices_vanishing_is_an_error(self):  # a renamed price class would otherwise skip everything silently
        no_price = Listing("alio", "1", "u", "dvigubas", None, 40.0)
        with mock.patch.dict(watch.PARSERS, {"alio": lambda html: [no_price]}), \
                mock.patch("watch.requests.get"):
            listings, errors = watch.fetch_site("alio", ["u"])
        self.assertTrue(any("price" in e for e in errors), errors)

    def test_discord_error_hides_webhook(self):
        url = "https://discord.com/api/webhooks/123/SECRETTOKEN"
        err = requests.ConnectionError(f"Max retries exceeded with url: /api/webhooks/123/SECRETTOKEN")
        with mock.patch("watch.requests.post", side_effect=err):
            with self.assertRaises(Exception) as ctx:
                watch.notify(url, listing("dvigubas"), "x")
        self.assertNotIn("SECRETTOKEN", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)


if __name__ == "__main__":
    unittest.main()
