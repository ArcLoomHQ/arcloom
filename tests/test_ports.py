import unittest

from arcloom.ports import Call, Driver, Finish, Value, View, Wait


class PortTests(unittest.TestCase):
    def test_view_has_only_the_four_public_fields(self):
        view = View("question", "deliver", Value("ref", "v1"), "review.accepted@1")
        self.assertEqual(view._fields, ("request", "phase", "previous", "signal"))
        with self.assertRaises(AttributeError):
            view.previous.text = "v2"
        with self.assertRaises(AttributeError):
            view.signal = "other"

    def test_driver_can_be_exercised_without_a_host(self):
        def choose(view):
            if view.previous is None:
                return Call("lookup@1", view.request, "review")
            if view.signal is None:
                return Wait("accept@1", "deliver")
            return Finish(view.previous.text)

        driver = Driver("review", "1", ("lookup@1",), ("accept@1",), choose)
        saved = Value("ref", "v1")
        self.assertEqual(driver.advance(View("x", "start")), Call("lookup@1", "x", "review"))
        self.assertEqual(driver.advance(View("x", "review", saved)), Wait("accept@1", "deliver"))
        self.assertEqual(driver.advance(View("x", "deliver", saved, "accept@1")), Finish("v1"))
