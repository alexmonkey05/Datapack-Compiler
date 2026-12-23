import json
import re
import unittest

from consts import planet_parser
from logger import L
from transform import DatapackGenerater, filedata, modify_file_data


class ComputeFusionTest(unittest.TestCase):
    def compile(self, source, version="26.3"):
        filedata.clear()
        generator = DatapackGenerater(version, filename="example/test2.planet", logger_level=L())
        tree = planet_parser.parse(modify_file_data(source))
        generator.pre_scan_functions(tree)
        generator.transform(tree)
        return {path.rsplit("/", 1)[-1]: text for path, text in filedata.items()}

    def providers(self, text):
        return [(body.split(" ", 1)[0], json.loads(body.split(" ", 1)[1]))
                for line in text.splitlines() if "set compute default " in line
                for body in [line.split("set compute default ", 1)[1]]]

    def test_integer_tree_preserves_parentheses_in_one_compute(self):
        output = self.compile("var result = (7 - 2)*(8+1)/3%4\n")["load.mcfunction"]
        self.assertEqual(self.providers(output), [("integer", {
            "type": "minecraft:floor_mod", "left": {
                "type": "minecraft:floor_div", "left": {
                    "type": "minecraft:mul", "inputs": [
                        {"type": "minecraft:sub", "left": 7, "right": 2},
                        {"type": "minecraft:add", "inputs": [8, 1]}]}, "right": 3}, "right": 4})])
        self.assertNotIn("run data get", output)
        self.assertEqual(len(output.splitlines()), 2)

    def test_addition_is_not_flattened_across_overflow_boundary(self):
        output = self.compile("var result = (2147483647+1) - 1\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        self.assertEqual(self.providers(output)[0][1]["left"],
                         {"type": "minecraft:add", "inputs": [2147483647, 1]})

    def test_float_binary_functions_form_one_storage_provider_tree(self):
        output = self.compile(
            "var a = 1.5\nvar b = 2\nvar c = 0.0001\n"
            "var result = multiply(divide(a,b), multiply(c,2))\n")["load.mcfunction"]
        providers = self.providers(output)
        self.assertEqual(len(providers), 1)
        self.assertEqual(providers[0][0], "float")
        root = providers[0][1]
        self.assertEqual(root["type"], "minecraft:mul")
        self.assertEqual(root["inputs"][0]["type"], "minecraft:div")
        self.assertEqual(root["inputs"][0]["left"]["path"], "data.pack_var_temp1")
        self.assertEqual(root["inputs"][1]["inputs"][0]["path"], "data.pack_var_temp3")
        self.assertNotIn("$(", output)
        self.assertNotIn("data remove storage", output)

    def test_integer_subexpression_enters_float_tree_through_from_int(self):
        output = self.compile("var result = multiply(7 - 3, divide(1,4))\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        mode, root = self.providers(output)[0]
        self.assertEqual(mode, "float")
        self.assertEqual(root["inputs"][0], {"type": "minecraft:from_int", "input": {
            "type": "minecraft:sub", "left": 7, "right": 3}})

    def test_float_to_integer_boundary_keeps_storage_conversion(self):
        output = self.compile("var result = multiply(1.5,2) + (3*4)\n")["load.mcfunction"]
        self.assertEqual([mode for mode, _ in self.providers(output)], ["float", "integer"])
        self.assertEqual(self.providers(output)[1][1]["inputs"][1],
                         {"type": "minecraft:mul", "inputs": [3, 4]})

    def test_integer_leaf_is_captured_before_later_call_changes_it(self):
        output = self.compile("var a = 7\ndef change() { a=0 return 3 }\n"
                              "var result = ((a+1)*2) + change()\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        mode, root = self.providers(output)[0]
        path = root["inputs"][0]["inputs"][0]["inputs"][0]["path"]
        self.assertNotEqual(path, "data.pack_var_temp1")
        self.assertLess(output.index(f"{path} int 1 run data get storage"),
                        output.index("function pack:change"))

    def test_float_leaf_is_captured_without_integer_rounding(self):
        output = self.compile("var a=0.0001\ndef change() { a=2 return 3 }\n"
                              "var result = multiply(divide(a,2),change())\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        root = self.providers(output)[0][1]
        path = root["inputs"][0]["left"]["path"]
        capture = f"{path} set from storage 40planet:value data.pack_var_temp1"
        self.assertLess(output.index(capture), output.index("function pack:change"))
        self.assertNotIn("run data get", output)

    def test_repeated_function_returns_keep_separate_reads(self):
        output = self.compile("def next() { return 3 }\n"
                              "var result = divide(multiply(next(),2),next())\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        root = self.providers(output)[0][1]
        self.assertNotEqual(root["left"]["inputs"][0]["path"], root["right"]["path"])
        first, remainder = output.split("function pack:next\n", 1)
        self.assertIn("set from storage 40planet:value temp.pack_fun_temp1",
                      remainder.split("function pack:next\n", 1)[0])

    def test_dynamic_index_capture_happens_before_side_effect(self):
        files = self.compile("var values=[7,3]\nvar i=0\ndef change() { i=1 return 2 }\n"
                             "var result = (values[i]+1)*change()\n")
        output = files["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 1)
        expanded = re.sub(r"function pack:(\d+) with storage 40planet:value data\n",
                          lambda match: files[match[1] + ".mcfunction"], output)
        self.assertLess(expanded.index("run data get storage 40planet:value data.pack_var_temp1[$("),
                        expanded.index("function pack:change"))

    def test_nonbinary_compute_call_remains_an_evaluation_boundary(self):
        output = self.compile("var result = multiply(sqrt(9), divide(1,2))\n")["load.mcfunction"]
        self.assertEqual(len(self.providers(output)), 2)
        self.assertEqual(self.providers(output)[0][1]["type"], "minecraft:sqrt")
        self.assertEqual(self.providers(output)[1][1]["inputs"][1]["type"], "minecraft:div")

    def test_previous_version_keeps_scoreboard_and_display_paths(self):
        output = self.compile("var result = (1+2)*3\nvar f = multiply(2,divide(7,2))\n",
                              "1.21")["load.mcfunction"]
        self.assertNotIn("set compute", output)
        self.assertIn("scoreboard players operation", output)
        self.assertIn("data modify entity", output)


if __name__ == "__main__":
    unittest.main()
