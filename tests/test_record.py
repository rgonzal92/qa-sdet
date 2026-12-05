"""`core.record`: what `dataclasses.dataclass` is to the type checker, at run time without its
import. Fields only. Each case is checked against the real dataclass, so what mypy believes is what runs."""

import dataclasses
import unittest

from support import core  # it puts lib/ on sys.path

BOTH = (("core", core.record),)


def canvas(make):
    @make
    class Canvas:
        """The image being annotated."""

        width: int
        height: int
        label: str = ""
        scale: float = 1.0

    return Canvas


class Record(unittest.TestCase):
    def each(self):
        for name, record in BOTH:
            with self.subTest(copy=name):
                yield canvas(record), canvas(dataclasses.dataclass)

    def test_a_record_takes_its_fields_by_position_or_by_name(self):
        for ours, real in self.each():
            for args, kw in (
                ((3, 4), {}),
                ((3,), {"height": 4}),
                ((), {"height": 4, "width": 3}),
                ((3, 4, "x", 2.0), {}),
            ):
                a, b = ours(*args, **kw), real(*args, **kw)
                self.assertEqual(vars(a), vars(b), (args, kw))
            self.assertEqual(ours.__doc__, "The image being annotated.")

    def test_a_field_without_a_default_must_be_given(self):
        for ours, real in self.each():
            for args, kw in (((), {}), ((3,), {}), ((), {"width": 3}), ((), {"label": "x"})):
                for cls in (ours, real):
                    with self.assertRaises(TypeError, msg=(cls, args, kw)):
                        cls(*args, **kw)

    def test_an_unknown_field_one_given_twice_or_one_too_many_is_refused(self):
        for ours, real in self.each():
            for args, kw in (((3, 4), {"depth": 1}), ((3, 4), {"width": 5}), ((3, 4, "x", 2.0, 9), {})):
                for cls in (ours, real):
                    with self.assertRaises(TypeError, msg=(cls, args, kw)):
                        cls(*args, **kw)

    def test_a_default_is_not_shared_state(self):  # the real one refuses a list, dict or set as a default: so do ours
        for name, record in BOTH:
            for bad in ([], {}, set()):
                for make in (record, dataclasses.dataclass):
                    with self.subTest(copy=name, default=bad, make=make.__name__), self.assertRaises(ValueError):

                        @make
                        class Shared:
                            items: list = bad

    def test_a_field_without_a_default_cannot_follow_one_with_a_default(self):
        for name, record in BOTH:
            for make in (record, dataclasses.dataclass):
                with self.subTest(copy=name, make=make.__name__), self.assertRaises(TypeError):

                    @make
                    class Wrong:
                        label: str = ""
                        width: int

    def test_a_field_can_be_set_after_the_record_is_made(self):
        for ours, real in self.each():
            a, b = ours(3, 4), real(3, 4)
            a.label = b.label = "later"
            self.assertEqual(vars(a), vars(b))

    def test_its_values_are_in_field_order(self):  # what a record's JSON is written from (jira_dups)
        for ours, real in self.each():
            a, b = ours(label="x", height=4, width=3), real(label="x", height=4, width=3)
            self.assertEqual(list(vars(a).items()), list(vars(b).items()))


class Replace(unittest.TestCase):
    """`core.replace`: what `dataclasses.replace` is, without its import."""

    def test_a_copy_with_the_fields_given_changed(self):
        ours, real = canvas(core.record), canvas(dataclasses.dataclass)
        a, b = ours(3, 4, "x"), real(3, 4, "x")
        for changes in ({}, {"label": "y"}, {"width": 5, "scale": 2.0}):
            with self.subTest(changes=changes):
                got = core.replace(a, **changes)
                self.assertIsNot(got, a)
                self.assertIs(type(got), ours)
                self.assertEqual(list(vars(got).items()), list(vars(dataclasses.replace(b, **changes)).items()))
        self.assertEqual(vars(a), {"width": 3, "height": 4, "label": "x", "scale": 1.0})  # the record itself kept

    def test_an_unknown_field_is_refused(self):
        ours, real = canvas(core.record), canvas(dataclasses.dataclass)
        for replace, rec in ((core.replace, ours(3, 4)), (dataclasses.replace, real(3, 4))):
            with self.subTest(replace=replace.__module__), self.assertRaises(TypeError):
                replace(rec, depth=1)


if __name__ == "__main__":
    unittest.main()
