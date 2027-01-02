import unittest

from modelryx.services.cad_dependencies import (
    configuration_graph_problem,
    is_managed_bom_reference,
    validate_configuration_graph,
)


class DependencyBomTests(unittest.TestCase):
    def test_dependency_only_edges_do_not_become_bom_lines(self):
        self.assertFalse(is_managed_bom_reference({"properties": {"is_bom_occurrence": False}}))
        self.assertTrue(is_managed_bom_reference({"properties": {"is_bom_occurrence": True}}))

    def test_older_worker_references_remain_supported(self):
        for reference in ({}, {"properties": None}, {"properties": {"configuration": "Default"}}):
            with self.subTest(reference=reference):
                self.assertTrue(is_managed_bom_reference(reference))


class ConfigurationGraphTests(unittest.TestCase):
    def setUp(self):
        root, pair, part = "root.sldasm", "pair.sldasm", "a.sldprt"

        def edge(parent, child, slot, config):
            return {
                "parent_logical_path": parent, "child_logical_path": child,
                "occurrence_key": str(slot),
                "properties": {
                    "configuration": config, "native_definition_id": child,
                    "native_component_id": slot,
                },
            }

        self.report = {
            "managed_bom_view": "structured-configuration-v1",
            "managed_bom_supported": True,
            "root_logical_path": root,
            "files": [{"logical_path": p} for p in (root, pair, part)],
            "native_definitions": [
                {"document_path": pair, "configuration": "Default", "definition_id": pair},
                {"document_path": part, "configuration": "Wide", "definition_id": part},
            ],
            "references": [
                edge(root, pair, 1, "Default"), edge(root, pair, 2, "Default"),
                edge(pair, part, 1, "Wide"),
            ],
            "configuration_mappings": [{
                "parent": pair, "parent_configuration": "Default",
                "destination": part, "slots": [1], "configuration": "Wide",
            }],
        }

    def test_repeated_subassembly_has_one_child_definition(self):
        validate_configuration_graph(self.report)
        validate_configuration_graph({"references": []})

    def test_wrong_owner_slot_or_selection(self):
        mapping = self.report["configuration_mappings"][0]
        for field, value in (
            ("parent", "root.sldasm"), ("parent_configuration", "Other"),
            ("slots", [2]), ("configuration", "Narrow"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_configuration_graph({
                    **self.report, "configuration_mappings": [{**mapping, field: value}],
                })

    def test_conflicting_configuration(self):
        self.report["references"][1]["properties"]["configuration"] = "Different"
        with self.assertRaises(ValueError):
            validate_configuration_graph(self.report)

    def test_duplicate_slot_with_different_occurrence_keys(self):
        self.report["references"][1]["properties"]["native_component_id"] = 1
        with self.assertRaisesRegex(ValueError, "slot"):
            validate_configuration_graph(self.report)

    def test_saved_selection_must_match(self):
        self.report["configuration_bindings"] = {"pair.sldasm": "Default", "a.sldprt": "Other"}
        with self.assertRaisesRegex(ValueError, "Saved configuration"):
            validate_configuration_graph(self.report)

    def test_cycle(self):
        self.report["references"][0]["parent_logical_path"] = "a.sldprt"
        self.report["references"][0]["occurrence_key"] = "3"
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            validate_configuration_graph(self.report)

    def test_problem_names_the_cause(self):
        self.assertIsNone(configuration_graph_problem(self.report))
        intro = "Invalid assembly configuration graph: "
        reference = {**self.report["references"][0], "properties": {}}
        for change, cause in (
            ({"root_logical_path": ""}, "Missing configuration document path"),
            ({"references": [reference]}, "The field configuration is missing"),
            ({"configuration_mappings": None}, "A field has a value of the wrong type"),
        ):
            with self.subTest(cause=cause), self.assertLogs("modelryx.cad", "WARNING"):
                problem = configuration_graph_problem({**self.report, **change})
                self.assertEqual(problem, intro + cause)
