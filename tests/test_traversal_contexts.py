import json
import re
import unittest

from consts import NEW_LINE, Function, VariableComet, planet_parser
from logger import L
from transform import DatapackGenerater, filedata, modify_file_data


class TraversalContextsTest(unittest.TestCase):
    def compile(self, source, version="26.3"):
        filedata.clear()
        generator = DatapackGenerater(
            version, filename="example/test2.planet", logger_level=L())
        tree = planet_parser.parse(modify_file_data(source))
        generator.pre_scan_functions(tree)
        generator.transform(tree)
        return generator, {path.rsplit("/", 1)[-1]: text for path, text in filedata.items()}

    def test_random_without_arguments_compiles(self):
        for version in ("1.21.5", "26.3"):
            with self.subTest(version=version):
                _, files = self.compile("var result = random()\nprint(random())\n", version)
                self.assertEqual(files["load.mcfunction"].count(
                    "float 0.001 run random value 0..1000\n"), 2)

    def test_random_rejects_arguments(self):
        with self.assertRaisesRegex(ValueError, "random expected to get 0 parameters"):
            self.compile("var result = random(1)\n")

    def test_inline_condition_has_its_own_variable_scope(self):
        generator, _ = self.compile(
            "execute(if function { var hidden = 2\nreturn 1 }) {\n/say pass\n}\n")
        self.assertNotIn("hidden", generator.variables)
        with self.assertRaisesRegex(ValueError, "not defined"):
            self.compile("execute(if function { var hidden = 2 return 1 }) { var ok = 1 } print(hidden)")

    def test_inline_condition_returns_have_no_internal_markers(self):
        _, files = self.compile(
            "execute(if function { if(1) { return 1 }\nreturn 0 }) {\n/say pass\n}\n")
        self.assertNotIn(NEW_LINE, "".join(files.values()))
        self.assertTrue(any("return run data get storage" in text for text in files.values()))

    def test_inline_condition_preserves_enclosing_function_returns(self):
        _, files = self.compile(
            "def check() { if(1) { return 7 }\n"
            "execute(if function { return 1 }) {\n/say pass\n}\nreturn 9 }\n")
        self.assertNotIn(NEW_LINE, "".join(files.values()))
        self.assertEqual(sum(text.count("temp.pack_fun_temp1 set from") for text in files.values()), 2)

    def test_callee_cannot_overwrite_live_caller_container(self):
        _, files = self.compile(
            "def number() { return (1+2)*3 }\nvar result = {first:7, second:number()}\n")
        container = re.search(r"data remove storage 40planet:value (temp\.pack_temp\d+)",
                              files["load.mcfunction"])[1]
        self.assertNotRegex(files["number.mcfunction"], rf"{re.escape(container)}(?=[.\[\s\"])")

    def test_named_functions_have_disjoint_temp_reuse_pools(self):
        _, files = self.compile(
            "def first() { return (1+2)*3 }\ndef second() { return (4+5)*6 }\n")
        first = set(re.findall(r"temp\.pack_temp\d+", files["first.mcfunction"]))
        second = set(re.findall(r"temp\.pack_temp\d+", files["second.mcfunction"]))
        self.assertTrue(first.isdisjoint(second))

    def test_while_resets_its_own_break_flags_before_entry(self):
        _, files = self.compile("while(1) { if(1) { break } }\n")
        flag = re.search(r"scoreboard players set #(temp\.pack_temp\d+) 40planet_num 1\nreturn 0",
                         "".join(files.values()))[1]
        self.assertTrue(files["load.mcfunction"].startswith(
            f"scoreboard players reset #{flag} 40planet_num\n"))

    def test_nested_while_does_not_consume_outer_break_flags(self):
        _, files = self.compile(
            "while(1) { if(1) { break }\nwhile(1) { if(1) { break } }\n}\n")
        flags = [re.search(r"scoreboard players set #(temp\.pack_temp\d+) 40planet_num 1\nreturn 0", text)[1]
                 for text in files.values() if "\nreturn 0\n" in text and "scoreboard players set #" in text]
        outer, inner = flags
        inner_body = next(text for text in files.values()
                          if "matches 1.. run function pack:3" in text)
        self.assertNotIn(outer, inner_body)
        self.assertIn(inner, inner_body)

    def test_equality_result_does_not_reuse_right_intermediate(self):
        for operator in ("==", "!="):
            with self.subTest(operator=operator):
                _, files = self.compile(f"var a = 9\nvar result = a {operator} ((1+2)*3)\n")
                load = files["load.mcfunction"]
                destination = re.search(
                    r"data modify storage 40planet:value (temp\.pack_temp\d+) "
                    r"set from storage 40planet:value data\.pack_var_temp1", load)[1]
                self.assertNotIn(f"{destination} set compute", load)

    def test_legacy_nested_arithmetic_uses_distinct_operand_scores(self):
        _, files = self.compile("var result = 1 + (2 * 3)\n", "1.21")
        destinations = re.findall(r"scoreboard players operation (\S+) 40planet_num", files["load.mcfunction"])
        self.assertEqual(len(destinations), 2)
        self.assertEqual(len(set(destinations)), 2)

    def test_comparison_operand_scores_do_not_overlap_called_function(self):
        _, files = self.compile(
            "def right() { var tmp = 3 < 4 return 3 }\nvar result = 9 < right()\n")
        targets = lambda text: set(re.findall(r"scoreboard players set (\S+) 40planet_num", text))
        self.assertTrue(targets(files["right.mcfunction"]).isdisjoint(targets(files["load.mcfunction"])))

    def test_logic_snapshot_does_not_reuse_right_intermediate(self):
        for operator in ("and", "or"):
            with self.subTest(operator=operator):
                _, files = self.compile(f"var a = 0\nvar result = a {operator} ((1+2)*3)\n")
                load = files["load.mcfunction"]
                snapshot = re.search(
                    r"data modify storage 40planet:value (temp\.pack_temp\d+) "
                    r"set from storage 40planet:value data\.pack_var_temp1", load)[1]
                self.assertNotIn(f"{snapshot} set compute", load)

    def test_compute_snapshot_survives_compound_right_function_call(self):
        _, files = self.compile(
            "var a = 7\ndef change() { a = 0 return 1 }\n"
            "var result = a + ((change()+2)*(3+4))\n")
        load = files["load.mcfunction"]
        snapshot = re.search(r"execute store result storage 40planet:value (\S+) int 1", load)[1]
        self.assertNotIn(f"{snapshot} set compute", load)

    def test_float_left_operand_survives_compound_right_arithmetic(self):
        _, files = self.compile("var result = 2.5 + ((1+2)*(3+4))\n")
        load = files["load.mcfunction"]
        snapshot = re.search(r"execute store result storage 40planet:value (\S+) int 1", load)[1]
        self.assertNotIn(f"{snapshot} set compute", load)

    def test_nested_same_function_call_does_not_overwrite_outer_arguments(self):
        _, files = self.compile(
            "def pick(var x, var y) { return x }\nvar result = pick(1, pick(2,3))\n")
        before, after = files["load.mcfunction"].split("function pack:pick\n", 1)
        self.assertIn("data.pack_var_temp1 set value 2", before)
        self.assertIn("data.pack_var_temp1 set value 1", after)

    def test_print_keeps_separate_values_from_repeated_function_calls(self):
        _, files = self.compile("def number() { return 1 }\nprint(number(), number())\n")
        tellraw = next(line for line in files["load.mcfunction"].splitlines() if line.startswith("tellraw @a "))
        paths = [item["nbt"] for item in json.loads(tellraw.removeprefix("tellraw @a "))
                 if isinstance(item, dict) and "nbt" in item]
        self.assertEqual(len(paths), 2)
        self.assertNotEqual(paths[0], paths[1])

    def test_print_captures_variable_before_later_argument_changes_it(self):
        _, files = self.compile("var x = 1\ndef change() { x = 2 return 2 }\nprint(x, change())\n")
        load = files["load.mcfunction"]
        tellraw = next(line for line in load.splitlines() if line.startswith("tellraw @a "))
        path = json.loads(tellraw.removeprefix("tellraw @a "))[0]["nbt"]
        self.assertNotEqual(path, "data.pack_var_temp1")
        self.assertLess(load.index(f"{path} set from storage"), load.index("function pack:change"))

    def test_empty_named_and_inline_functions_still_have_output_files(self):
        _, files = self.compile("def noop() {}\nnoop()\nexecute(if function {}) { noop() }\n")
        self.assertIn("noop.mcfunction", files)
        inline = re.search(r"execute if function pack:(\d+) run", files["load.mcfunction"])[1]
        self.assertIn(inline + ".mcfunction", files)

    def test_print_literal_and_selector_components_are_preserved(self):
        _, files = self.compile('print("hello", @a[tag=ready], 7)\n')
        tellraw = next(line for line in files["load.mcfunction"].splitlines() if line.startswith("tellraw @a "))
        self.assertEqual(json.loads(tellraw.removeprefix("tellraw @a ")),
                         [{"text": "hello"}, " ", {"selector": "@a[tag=ready]"}, " ", {"text": "7"}])

    def test_nested_function_registration_preserves_outer_returns(self):
        generator, files = self.compile(
            "def outer() { if(1) { return 7 }\ndef helper() { return 2 }\nreturn 9 }\nouter()\n")
        self.assertIn("helper", generator.functions)
        self.assertNotIn(NEW_LINE, "".join(files.values()))
        self.assertEqual(sum(text.count("temp.pack_fun_temp1 set from") for text in files.values()), 2)
        self.assertIn("temp.pack_fun_temp2 set from", files["helper.mcfunction"])
        self.assertNotIn("temp.pack_fun_temp1 set from", files["helper.mcfunction"])

    def test_module_call_uses_same_safe_argument_binding(self):
        filedata.clear()
        generator = DatapackGenerater("26.3", filename="example/test2.planet", logger_level=L())
        function = Function("pick", "function", [VariableComet("x", "data.pack_mod_var_temp1"),
                                                VariableComet("y", "data.pack_mod_var_temp2")],
                            "temp.pack_mod_fun_temp1")
        generator.modules["mod"] = {"functions": {"pick": function}}
        generator.add_var("mod", NEW_LINE + "module")
        generator.add_var(function.temp, function.temp)
        tree = planet_parser.parse("var result = mod.pick(1, mod.pick(2, 3))\n")
        generator.transform(tree)
        load = next(text for path, text in filedata.items() if path.endswith("load.mcfunction"))
        before, after = load.split("function pack:mod/pick\n", 1)
        self.assertIn("data.pack_mod_var_temp1 set value 2", before)
        self.assertIn("data.pack_mod_var_temp1 set value 1", after)


if __name__ == "__main__":
    unittest.main()
