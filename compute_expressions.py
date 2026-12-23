"""Build nested binary compute providers without materializing every intermediate value."""

from dataclasses import dataclass, field
import json
import math

from lark import Tree

from compute_functions import FLOAT_BINARY_FUNCTIONS
from compute_operations import _may_change_operand, integer_constant
from consts import CNAME, STORAGE_NAME, CometToken, error_as_txt


INTEGER_OPERATORS = {
    "add": "add", "sub": "sub", "mul": "mul", "div": "floor_div", "mod": "floor_mod",
}


@dataclass
class StorageRead:
    provider: dict
    mode: str


@dataclass
class Expression:
    mode: str
    provider: object
    command: str = ""
    reads: list = field(default_factory=list)


def is_float_binary(tree):
    return (isinstance(tree, Tree) and tree.data == "function_call"
            and tree.children[0].value in FLOAT_BINARY_FUNCTIONS)


def _storage(path):
    return {"type": "minecraft:storage", "storage": STORAGE_NAME, "path": path}


def _store(path, expression):
    body = json.dumps(expression.provider, separators=(",", ":"))
    return f"data modify storage {STORAGE_NAME} {path} set compute default {expression.mode} {body}\n"


class ProviderBuilder:
    def __init__(self, generator):
        self.generator = generator
        self.consumed = set()
        self.cleanup = []

    def hold(self, path):
        root = ".".join(path.split("[", 1)[0].split(".")[:2])
        # 멤버 접근이 반납한 부모 temp도 provider가 읽기 전까지는 재사용하면 안 된다.
        if root.startswith("temp."):
            if root in self.generator.used_temp:
                self.generator.used_temp.remove(root)
            self.consumed.add(root)

    def read(self, path, mode, command=""):
        self.hold(path)
        provider = _storage(path)
        return Expression(mode, provider, command, [StorageRead(provider, mode)])

    def spec(self, tree):
        if not isinstance(tree, Tree):
            return None
        if tree.data in INTEGER_OPERATORS:
            name = INTEGER_OPERATORS[tree.data]
            fields = ("inputs",) if name in ("add", "mul") else ("left", "right")
            return "integer", name, fields, tree.children
        if is_float_binary(tree):
            token = tree.children[0]
            name, fields = FLOAT_BINARY_FUNCTIONS[token.value]
            arguments = tree.children[1].children if len(tree.children) > 1 else []
            self.generator.is_parameter_cnt(token.value, arguments, 2, token)
            return "float", name, fields, [argument.children[0] for argument in arguments]
        return None

    def protect(self, expression, later_commands):
        commands = ""
        remaining = []
        captured = {}
        for read in expression.reads:
            path = read.provider["path"]
            if not _may_change_operand(path, later_commands):
                remaining.append(read)
                continue
            key = path, read.mode
            if key not in captured:
                snapshot = self.generator.get_var_temp()
                # provider 평가를 뒤로 미루더라도 원본 읽기는 오른쪽 부작용보다 먼저 보관한다.
                if read.mode == "integer":
                    commands += (f"execute store result storage {STORAGE_NAME} {snapshot} int 1 "
                                 f"run data get storage {STORAGE_NAME} {path}\n")
                else:
                    commands += f"data modify storage {STORAGE_NAME} {snapshot} set from storage {STORAGE_NAME} {path}\n"
                self.cleanup.append(snapshot)
                captured[key] = snapshot
            read.provider["path"] = captured[key]
        expression.reads = remaining
        return commands

    def leaf(self, node, mode):
        token = self.generator.visit(node)
        value = token.value
        if token.type == CNAME:
            self.generator.is_defined(token)
        if value in self.generator.variables:
            self.consumed.add(value)
            command = (token.command or "") if isinstance(token, CometToken) else ""
            return self.read(self.generator.variables[value][-1].temp, mode, command)
        if mode == "float":
            try:
                numeric = float(value.rstrip("bdf"))
                if not math.isfinite(numeric):
                    raise ValueError
            except (ValueError, AttributeError):
                raise ValueError(error_as_txt(token, "InvalidSyntaxError", self.generator.filename,
                                             "multiply/divide expects numeric arguments"))
            return Expression(mode, numeric)
        literal = integer_constant(value)
        if literal is not None:
            return Expression(mode, literal)
        # 비정수 리터럴의 정수 연산은 기존 data-get 정수화 규칙을 유지한다.
        path, command = self.generator.to_storage(token)
        self.hold(path)
        snapshot = self.generator.get_var_temp()
        self.cleanup.append(snapshot)
        command += (f"execute store result storage {STORAGE_NAME} {snapshot} int 1 "
                    f"run data get storage {STORAGE_NAME} {path}\n")
        return Expression(mode, _storage(snapshot), command)

    def build(self, tree, expected_mode):
        spec = self.spec(tree)
        if spec is None:
            return self.leaf(tree, expected_mode)
        mode, name, fields, children = spec
        left = self.build(children[0], mode)
        right = self.build(children[1], mode)
        capture = self.protect(left, right.command)
        provider = {"type": "minecraft:" + name}
        if fields == ("inputs",):
            provider["inputs"] = [left.provider, right.provider]
        else:
            provider.update(zip(fields, (left.provider, right.provider)))
        expression = Expression(mode, provider, left.command + capture + right.command,
                                left.reads + right.reads)
        if mode == "integer" and expected_mode == "float":
            expression.provider = {"type": "minecraft:from_int", "input": provider}
            expression.mode = "float"
        elif mode == "float" and expected_mode == "integer":
            # float→integer의 기존 storage 변환 동작은 새 반올림 규칙으로 바꾸지 않는다.
            path = self.generator.get_temp()
            expression = self.read(path, "integer", expression.command + _store(path, expression))
        return expression


def compile_compute_expression(generator, tree):
    builder = ProviderBuilder(generator)
    mode = builder.spec(tree)[0]
    expression = builder.build(tree, mode)
    result = generator.get_temp()
    command = expression.command + _store(result, expression)
    command += "".join(f"data remove storage {STORAGE_NAME} {path}\n" for path in builder.cleanup)
    generator.add_var(result, result)
    for path in builder.consumed:
        generator.add_used_temp(path)
    meta = tree.meta
    return CometToken("operator", result, meta.start_pos, end_pos=meta.end_pos,
                      column=meta.column, command=command, line=meta.line)
