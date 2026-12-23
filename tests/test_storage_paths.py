import json
import re
import unittest
from unittest.mock import patch

from lark import Token

from compute_operations import compute_operator
from consts import CNAME, STORAGE_NAME, CometToken, planet_parser
from logger import L
from transform import DatapackGenerater, filedata, modify_file_data


class StoragePathsTest(unittest.TestCase):
    def generator(self, **kwargs):
        return DatapackGenerater(
            "26.3", filename="example/test2.planet", logger_level=L(), **kwargs)

    def compile(self, source, version="26.3"):
        filedata.clear()
        generator = DatapackGenerater(
            version, filename="example/test2.planet", logger_level=L())
        tree = planet_parser.parse(modify_file_data(source))
        generator.pre_scan_functions(tree)
        generator.transform(tree)
        return {path.rsplit("/", 1)[-1]: text for path, text in filedata.items()}

    def test_reads_borrow_resolved_paths_without_allocating(self):
        for path in ("data.pack_var_temp1", "data.pack_var_temp1.flag",
                     "data.pack_var_temp1[0]", "data.pack_var_temp1[$(pack_var_temp2)]",
                     "temp.pack_temp1"):
            with self.subTest(path=path):
                generator = self.generator()
                generator.add_var("source", path)
                generator.used_temp.append("temp.pack_temp9")
                token = CometToken(CNAME, "source", command="function pack:prepare\n")
                with patch.object(generator, "get_temp", side_effect=AssertionError("allocation")):
                    self.assertEqual(generator.to_storage(token),
                                     (path, "function pack:prepare\n"))
                self.assertEqual(generator.used_temp, ["temp.pack_temp9"])

    def test_explicit_copy_captures_resolved_path_after_setup(self):
        generator = self.generator()
        generator.add_var("source", "data.pack_var_temp1.flag")
        token = CometToken(CNAME, "source", command="function pack:prepare\n")
        path, command = generator.to_storage(token, copy=True)
        self.assertEqual(command,
                         f"data remove storage {STORAGE_NAME} {path}\n"
                         "function pack:prepare\n"
                         f"data modify storage {STORAGE_NAME} {path} set from storage "
                         f"{STORAGE_NAME} data.pack_var_temp1.flag\n")

    def test_literals_still_materialize(self):
        for kind, value, stored in (("INT", "42", "42"),
                                    ("ESCAPED_STRING", '"hello"', '"hello"'),
                                    ("selector", "@s", '"@s"')):
            with self.subTest(value=value):
                generator = self.generator()
                path, command = generator.to_storage(Token(kind, value))
                self.assertEqual(command,
                                 f"data modify storage {STORAGE_NAME} {path} set value {stored}\n")

    def test_only_owned_temp_roots_enter_reuse_pool(self):
        for kwargs, root in (({}, "temp.pack_temp1"),
                             ({"is_module": True, "module_name": "mod"}, "temp.pack_mod_temp1")):
            with self.subTest(root=root):
                generator = self.generator(**kwargs)
                for path in (root + ".flag", root + "[0]", "data.pack_temp1",
                             "temp.pack_fun_temp1", "temp.other_temp1"):
                    generator.add_var(path, path)
                    generator.add_used_temp(path)
                    self.assertIn(path, generator.variables)
                self.assertEqual(generator.used_temp, [])
                generator.add_var(root, root)
                generator.add_used_temp(root)
                generator.add_used_temp(root)
                self.assertEqual(generator.used_temp, [root])
                self.assertNotIn(root, generator.variables)

    def test_conditions_and_simple_logic_read_members_directly(self):
        for version in ("1.21", "26.3"):
            with self.subTest(version=version):
                files = self.compile(
                    "var obj = {flag:1}\nvar a = [1,0]\n"
                    "var x = obj.flag and a[0]\nvar y = obj.flag or a[1]\n"
                    "var z = !(a[0])\nif (obj.flag) {\n/say yes\n}\n", version)
                output = "".join(files.values())
                self.assertNotRegex(output, r"set from storage 40planet:value data\.pack_var_temp[12][.\[]")
                self.assertIn("run data get storage 40planet:value data.pack_var_temp1.flag", output)
                self.assertIn("run data get storage 40planet:value data.pack_var_temp2[0]", output)

    def test_logic_captures_left_before_right_can_change_source(self):
        for operator in ("and", "or"):
            for left in ("a", "obj.flag", "values[i]", "change()"):
                with self.subTest(operator=operator, left=left):
                    files = self.compile(
                        "var a = 1\nvar obj = {flag:1}\nvar values = [1,0]\nvar i = 0\n"
                        "def change() { a = 0\nobj.flag = 0\ni = 1\nreturn 1 }\n"
                        f"var result = {left} {operator} change()\n")
                    # Expand only the snapshot macro so its ordering is visible.
                    load = files["load.mcfunction"]
                    load = re.sub(
                        r"function pack:(\d+) with storage 40planet:value data\n",
                        lambda match: files[match[1] + ".mcfunction"], load)
                    before_call, after_call = load.rsplit("function pack:change\n", 1)
                    snapshot = re.search(
                        r"data modify storage 40planet:value (temp\.pack_temp\d+) "
                        r"set from storage 40planet:value (\S+)\n$", before_call)
                    self.assertIsNotNone(snapshot)
                    self.assertIn(f"run data get storage 40planet:value {snapshot[1]}\n", after_call)

    def test_compute_reads_members_without_operand_temps(self):
        output = "".join(self.compile(
            "var a = [1,2]\nvar result = a[0] + a[1]\n").values())
        self.assertNotIn("set from storage 40planet:value data.pack_var_temp1[", output)
        self.assertNotIn("run data get", output)
        provider = self.providers(output)[0]
        self.assertEqual([item["path"] for item in provider["inputs"]],
                         ["data.pack_var_temp1[0]", "data.pack_var_temp1[1]"])

    def providers(self, output):
        return [json.loads(line.split("set compute default integer ")[1])
                for line in output.splitlines() if "set compute default integer " in line]

    def test_compute_constants_are_inline_providers(self):
        for operator, name in (("+", "add"), ("-", "sub"), ("*", "mul"),
                               ("/", "floor_div"), ("%", "floor_mod")):
            with self.subTest(operator=operator):
                output = "".join(self.compile(f"var result = 7 {operator} 3\n").values())
                self.assertNotIn("run data get", output)
                self.assertEqual(len(output.splitlines()), 2)
                expected = {"type": "minecraft:" + name}
                if operator in ("+", "*"):
                    expected["inputs"] = [7, 3]
                else:
                    expected.update(left=7, right=3)
                self.assertEqual(self.providers(output), [expected])

    def test_compute_variables_and_constants_need_only_result_temp(self):
        for expression, expected in (("a + b", ["a", "b"]),
                                     ("a + 3", ["a", 3]),
                                     ("-2147483648 + a", [-2147483648, "a"]),
                                     ("a + 2147483647", ["a", 2147483647]),
                                     ("a + -128b", ["a", -128])):
            with self.subTest(expression=expression):
                output = "".join(self.compile(
                    "var a = 7\nvar b = 3\n" + f"var result = {expression}\n").values())
                self.assertNotIn("run data get", output)
                self.assertEqual(set(re.findall(r"temp\.pack_temp\d+", output)), {"temp.pack_temp1"})
                paths = {"a": "data.pack_var_temp1", "b": "data.pack_var_temp2"}
                inputs = [{"type": "minecraft:storage", "storage": STORAGE_NAME, "path": paths[value]}
                          if isinstance(value, str) else value for value in expected]
                self.assertEqual(self.providers(output)[0]["inputs"], inputs)

    def test_compute_pure_nested_arithmetic_does_not_copy_variable(self):
        output = "".join(self.compile(
            "var a = 7\nvar b = 3\nvar result = a + (b + 1)\n").values())
        self.assertNotIn("run data get", output)
        self.assertEqual(len(self.providers(output)), 1)
        outer = self.providers(output)[0]
        self.assertEqual(outer["inputs"][1]["inputs"][0]["path"], "data.pack_var_temp2")
        self.assertEqual(outer["inputs"][0]["path"], "data.pack_var_temp1")

    def test_compute_captures_before_call_can_change_variable_or_index(self):
        for left in ("a", "values[i]", "change()"):
            with self.subTest(left=left):
                files = self.compile(
                    "var a = 7\nvar values = [7,3]\nvar i = 0\n"
                    "def change() { a = 3\ni = 1\nreturn 2 }\n"
                    f"var result = {left} + change()\n")
                load = files["load.mcfunction"]
                load = re.sub(r"function pack:(\d+) with storage 40planet:value data\n",
                              lambda match: files[match[1] + ".mcfunction"], load)
                before, after = load.rsplit("function pack:change\n", 1)
                snapshot = re.search(
                        r"execute store result storage 40planet:value (\S+) "
                    r"int 1 run data get storage 40planet:value \S+\n$", before)
                self.assertIsNotNone(snapshot)
                provider = self.providers(after)[0]
                self.assertEqual(provider["inputs"][0]["path"], snapshot[1])
                self.assertEqual(provider["inputs"][1]["path"], "temp.pack_fun_temp1")

    def test_compute_float_literals_keep_legacy_integer_conversion(self):
        output = "".join(self.compile("var result = -2.5 + 3\n").values())
        self.assertIn("set value -2.5", output)
        self.assertEqual(output.count("int 1 run data get"), 1)
        self.assertEqual(self.providers(output)[0]["inputs"][1], 3)

    def test_compute_checks_writes_to_operand_and_dynamic_index(self):
        for source, target, copied in (
                ("data.pack_var_temp1", "data.pack_var_temp1", True),
                ("data.pack_var_temp1.flag", "data.pack_var_temp1", True),
                ("data.pack_var_temp1", "data.pack_var_temp1.flag", True),
                ("data.pack_var_temp1", "data.pack_var_temp10", False),
                ("data.pack_var_temp1[$(pack_var_temp2)]", "data.pack_var_temp2", True),
                ("data.pack_var_temp1", "temp.pack_temp99", False),
                ("data.pack_var_temp1", "data", True)):
            for mutation in (f"data modify storage {STORAGE_NAME} {target} set value 0\n",
                             f"data remove storage {STORAGE_NAME} {target}\n",
                             f"execute store result storage {STORAGE_NAME} {target} int 1 "
                             "run time query gametime\n"):
                with self.subTest(source=source, mutation=mutation):
                    generator = self.generator()
                    generator.add_var("left", source)
                    generator.add_var("right", "data.pack_var_temp3")
                    result = compute_operator(generator, [
                        Token(CNAME, "left"), CometToken(CNAME, "right", command=mutation)], "+")
                    self.assertEqual("int 1 run data get" in result.command, copied)
                    if copied:
                        self.assertLess(result.command.index("int 1 run data get"),
                                        result.command.index(mutation))

    def test_legacy_arithmetic_still_uses_scoreboard(self):
        output = "".join(self.compile("var a = 7\nvar result = a + 3\n", "1.21").values())
        self.assertNotIn("set compute", output)
        self.assertIn("scoreboard players operation", output)

    def test_dynamic_return_uses_fixed_snapshot_path(self):
        files = self.compile(
            "var a = [1,2]\nvar i = 0\ndef value() { return a[i] }\nvar x = value()\n")
        function = files["value.mcfunction"]
        self.assertNotIn("$(", function)
        self.assertRegex(function, r"return run data get storage 40planet:value temp\.pack_temp\d+")
        self.assertTrue(any("set from storage 40planet:value data.pack_var_temp1[$(" in text
                            for text in files.values()))

    def assert_container_not_overwritten(self, source):
        output = self.compile(source)["load.mcfunction"]
        assignment = output.splitlines()[-1]
        container = re.search(r"set from storage 40planet:value (temp\.pack_temp\d+)$", assignment)[1]
        start = re.search(
            rf"(?:data remove storage 40planet:value {re.escape(container)}|"
            rf"data modify storage 40planet:value {re.escape(container)} set value)\b", output).start()
        construction = output[start:]
        self.assertNotIn(f"data modify storage {STORAGE_NAME} {container} set compute", construction)
        self.assertNotIn(f"execute store result storage {STORAGE_NAME} {container} int", construction)
        return container, construction

    def test_object_reserves_container_before_child_arithmetic(self):
        container, commands = self.assert_container_not_overwritten(
            "var draw_data\nvar node\nvar node_data\nvar test = {\n"
            "source:draw_data.node, target:node,\n"
            "dx:(node_data.x-draw_data.x)*0.0001,\n"
            "dy:(node_data.y-draw_data.y)*0.0001,\n"
            "sx:draw_data.x*0.0001, sy:draw_data.y*0.0001\n}\n")
        for field in ("source", "target", "dx", "dy", "sx", "sy"):
            self.assertIn(f"{container}.{field} set from storage", commands)

    def test_array_reserves_container_before_child_arithmetic(self):
        container, commands = self.assert_container_not_overwritten(
            "var a = 7\nvar result = [a, (a+1)*2, a*0.0001]\n")
        self.assertEqual(commands.count(f"{container} append from storage"), 3)

    def test_nested_containers_reserve_distinct_live_destinations(self):
        for expression in ("{head:a, child:{head:a, value:(a+1)*2}, tail:(a+2)*3}",
                           "[a, [a, (a+1)*2], (a+2)*3]"):
            with self.subTest(expression=expression):
                self.assert_container_not_overwritten(f"var a = 7\nvar result = {expression}\n")


if __name__ == "__main__":
    unittest.main()
