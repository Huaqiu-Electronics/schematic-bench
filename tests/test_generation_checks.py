"""Acceptance checks on KiCad XML and placed symbol geometry."""

import sys
import tempfile
import unittest
from pathlib import Path

from schematic_bench.generation.check_schematic import AmbiguousNetlist, compare_netlists, read_netlist

try:
    from schematic_bench.generation.kicad_geometry import geometry_checks
except ImportError:
    geometry_checks = None


class NetlistTests(unittest.TestCase):
    def read_export(self, nets, components='<comp ref="R1"/><comp ref="R2"/>'):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "net.xml"
            path.write_text(
                f'<export><components>{components}</components>'
                f'<nets>{nets}</nets></export>',
                encoding="utf-8",
            )
            return read_netlist(path)

    def test_labeled_network_can_replace_direct_wire(self):
        reference = self.read_export(
            '<net code="1" name="Net-(R1-Pad1)"><node ref="R1" pin="1"/><node ref="R2" pin="1"/></net>'
            '<net code="2" name="/unconnected-(R1-Pad2)"><node ref="R1" pin="2"/></net>'
        )
        candidate = self.read_export(
            '<net code="50" name="unconnected-(R1-Pad2)"><node ref="R1" pin="2"/></net>'
            '<net code="13" name="/RESET"><node ref="R2" pin="1"/><node ref="R1" pin="1"/></net>'
        )
        self.assertEqual(compare_netlists(reference, candidate)[0], [])

    def test_missing_singleton_is_a_difference(self):
        reference = self.read_export('<net name="/RESET"><node ref="R1" pin="1"/></net>')
        candidate = self.read_export('')
        issues, _ = compare_netlists(reference, candidate)
        self.assertEqual([issue["code"] for issue in issues], ["net_partition"])

    def test_endpoint_assigned_to_multiple_nets_is_ambiguous(self):
        with self.assertRaises(AmbiguousNetlist):
            self.read_export(
                '<net name="A"><node ref="R1" pin="1"/></net>'
                '<net name="B"><node ref="R1" pin="1"/></net>'
            )

    def test_two_explicit_names_can_describe_the_same_network(self):
        net = '<net name="/RESET"><node ref="R1" pin="1"/></net>'
        reference = self.read_export(net)
        candidate = self.read_export(net.replace("/RESET", "/RESET_N"))
        self.assertEqual(compare_netlists(reference, candidate)[0], [])

    def test_open_short_and_wrong_pin_change_partition(self):
        a = '<node ref="R1" pin="1"/>'
        b = '<node ref="R2" pin="1"/>'
        c = '<node ref="R2" pin="2"/>'
        expected = '<net name="/SIGNAL">' + a + b + '</net><net name="/OTHER">' + c + '</net>'
        cases = {
            "open": '<net name="/SIGNAL">' + a + '</net><net>' + b + '</net><net name="/OTHER">' + c + '</net>',
            "short": '<net name="/SIGNAL">' + a + b + c + '</net>',
            "wrong_pin": '<net name="/SIGNAL">' + a + c + '</net><net name="/OTHER">' + b + '</net>',
        }
        reference = self.read_export(expected)
        for name, nets in cases.items():
            with self.subTest(name=name):
                issues, _ = compare_netlists(reference, self.read_export(nets))
                self.assertEqual([issue["code"] for issue in issues], ["net_partition"])

    def test_component_inventory_is_checked_even_if_no_pins_are_exported(self):
        reference = self.read_export("")
        candidate = self.read_export("", '<comp ref="R1"/>')
        self.assertEqual(compare_netlists(reference, candidate)[0], [
            {"code": "component_inventory", "missing": ["R2"], "unexpected": []},
        ])


@unittest.skipUnless(geometry_checks, "Shapely 2.x is required")
class GeometryTests(unittest.TestCase):
    def inspect(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.kicad_sch"
            path.write_text(
                '(kicad_sch (paper "User" 20 20)'
                ' (lib_symbols (symbol "Test:R" (symbol "R_0_1"'
                ' (rectangle (start -2 2) (end 2 -2) (stroke (width 0)) (fill (type none))))'
                ' (symbol "R_1_1" (pin passive line (at -3 0 0) (length 1)))))'
                f' {content})',
                encoding="utf-8",
            )
            return geometry_checks(path, "hard-checks.json")

    @staticmethod
    def symbol(ref, x, y, angle=0):
        return (f'(symbol (lib_id "Test:R") (at {x} {y} {angle}) (uuid "{ref}")'
                f' (unit 1) (property "Reference" "{ref}"))')

    def test_contact_at_pin_and_body_boundary_is_allowed(self):
        items = self.symbol("R1", 5, 5) + self.symbol("R2", 9, 5)
        items += '(wire (pts (xy 1 5) (xy 2 5)))'
        checks = self.inspect(items)
        self.assertEqual({name: check["status"] for name, check in checks.items()}, {
            "no_wire_through_symbols": "passed", "no_symbol_overlap": "passed", "symbols_within_sheet": "passed",
        })

    def test_wire_through_body_is_located(self):
        checks = self.inspect(self.symbol("R1", 5, 5) + '(wire (pts (xy 1 5) (xy 8 5)) (uuid "wire-1"))')
        violation = checks["no_wire_through_symbols"]
        self.assertEqual(violation["status"], "failed")
        self.assertEqual(violation["issues"][0]["wire_uuid"], "wire-1")
        self.assertEqual(violation["issues"][0]["symbol"]["reference"], "R1")
        self.assertEqual(checks["no_symbol_overlap"]["status"], "passed")

    def test_embedded_definition_name_can_differ_from_library_id(self):
        placed = self.symbol("R1", 5, 5).replace('(lib_id "Test:R")', '(lib_name "Test:R") (lib_id "Test:Original")')
        checks = self.inspect(placed + '(wire (pts (xy 1 5) (xy 8 5)))')
        self.assertEqual(checks["no_wire_through_symbols"]["status"], "failed")
        self.assertEqual(checks["no_symbol_overlap"]["status"], "passed")

    def test_overlap_checks_each_placed_symbol(self):
        checks = self.inspect(self.symbol("R1", 5, 5) + self.symbol("R2", 6, 6))
        self.assertEqual(checks["no_symbol_overlap"]["status"], "failed")
        self.assertEqual(checks["no_wire_through_symbols"]["status"], "passed")

    def test_rotated_visible_pin_may_protrude_outside_while_body_fits(self):
        checks = self.inspect(self.symbol("R1", 10, 17.5, 90))
        self.assertEqual(checks["symbols_within_sheet"]["status"], "failed")
        self.assertEqual(checks["symbols_within_sheet"]["issues"][0]["symbol_bounds_mm"][3], 20.5)

    def test_missing_child_sheet_blocks_success_but_keeps_known_violation(self):
        items = self.symbol("R1", 5, 5) + self.symbol("R2", 6, 6)
        items += '(sheet (property "Sheetfile" "missing.kicad_sch"))'
        checks = self.inspect(items)
        self.assertEqual(checks["no_symbol_overlap"]["status"], "failed")
        self.assertEqual(checks["symbols_within_sheet"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
