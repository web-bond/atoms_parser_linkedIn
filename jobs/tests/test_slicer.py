from django.test import SimpleTestCase

from jobs.services.slicer import DAY, make_slice, slice_key, slice_params, split_slice

REGIONS = [("1", "Texas", "United States"), ("2", "Ohio", "United States")]


class SlicerTests(SimpleTestCase):
    def test_country_splits_to_regions_keeping_window(self):
        root = make_slice("103644278", "United States", "country", 7 * DAY)
        children = split_slice(root, REGIONS)
        self.assertEqual([c["location"] for c in children], ["Texas, United States", "Ohio, United States"])
        self.assertTrue(all(c["tpr"] == 7 * DAY and c["level"] == "region" for c in children))

    def test_country_without_regions_splits_by_time(self):
        root = make_slice("101282230", "Germany", "country")
        self.assertEqual(split_slice(root, [])[0]["tpr"], 30 * DAY)

    def test_time_chain(self):
        s = make_slice("1", "Texas, United States", "region")
        chain = []
        while True:
            children = split_slice(s)
            if not children:
                break
            s = children[0]
            chain.append(s["tpr"])
        self.assertEqual(chain, [30 * DAY, 7 * DAY, DAY])

    def test_window_not_in_list(self):
        s = make_slice("1", "X", "region", 3 * DAY)
        self.assertEqual(split_slice(s)[0]["tpr"], DAY)

    def test_params_and_key(self):
        s = make_slice("1", "Texas, United States", "region", DAY)
        self.assertEqual(slice_params(s, "Python")["f_TPR"], "r86400")
        self.assertNotIn("f_TPR", slice_params(make_slice("1", "X", "region"), "Python"))
        self.assertEqual(slice_key(s), "1:86400")
