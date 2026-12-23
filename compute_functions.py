"""Numeric built-ins backed by Minecraft 26.3 context number providers."""

import json
import math

from compute_operations import _may_change_operand
from consts import CNAME, COMPUTE_FUNCTIONS, STORAGE_NAME, CometToken, error_as_txt


FLOAT_BINARY_FUNCTIONS = {
    "multiply": ("mul", ("inputs",)),
    "divide": ("div", ("left", "right")),
}


def compute_function(generator, items):
    token = items[0]
    name = token.value

    def fail(message, error="InvalidSyntaxError", location=token):
        raise ValueError(error_as_txt(location, error, generator.filename, message))

    if generator.version < 260300:
        fail(f"{name} requires Minecraft 26.3 or later", "VersionError")
    binary = name in FLOAT_BINARY_FUNCTIONS
    if binary:
        provider_name, fields = FLOAT_BINARY_FUNCTIONS[name]
        mode = "float"
    else:
        mode, fields = COMPUTE_FUNCTIONS[name]
        provider_name = name
    arguments = [node.children[0] for node in items[1].children] if len(items) > 1 else []
    variadic = fields == ("inputs",)
    if binary:
        # mul provider의 inputs는 가변 길이지만 기존 multiply API는 인자 두 개를 받는다.
        generator.is_parameter_cnt(name, arguments, 2, token)
    elif variadic:
        if not arguments:
            fail(f"{name} expected at least 1 parameter")
    else:
        generator.is_parameter_cnt(name, arguments, len(fields), token)

    commands = ""
    operands = []
    snapshots = []
    consumed = []
    for index, argument in enumerate(arguments):
        value = argument.value
        if argument.type == CNAME:
            generator.is_defined(argument)
        if value in generator.variables:
            if isinstance(argument, CometToken):
                commands += argument.command
            path = generator.variables[value][-1].temp
            later = "".join(item.command or "" for item in arguments[index + 1:]
                            if isinstance(item, CometToken))
            if not binary or _may_change_operand(path, later):
                snapshot = generator.get_var_temp()
                # 뒤쪽 인자가 원본을 바꿀 때만 NBT 그대로 보관해 소수를 정수화하지 않는다.
                commands += f"data modify storage {STORAGE_NAME} {snapshot} set from storage {STORAGE_NAME} {path}\n"
                snapshots.append(snapshot)
                path = snapshot
            if binary:
                operands.append(json.dumps({"type": "minecraft:storage", "storage": STORAGE_NAME,
                                            "path": path}, separators=(",", ":")))
            else:
                operands.append(f"$(%s)" % path.removeprefix("data."))
            consumed.append(value)
        else:
            try:
                numeric = float(value.rstrip("bdf"))
                if not math.isfinite(numeric):
                    raise ValueError
            except (ValueError, AttributeError):
                fail(f"{name} expects numeric arguments", location=argument)
            integer_input = mode == "integer" and not (name == "binomial" and index == 1)
            if integer_input:
                if not numeric.is_integer() or not -2147483648 <= numeric <= 2147483647:
                    fail(f"{name} expects a 32-bit integer for {fields[index]}", location=argument)
                numeric = int(numeric)
            operands.append(json.dumps(numeric))

    if variadic:
        body = '"inputs":[' + ",".join(operands) + "]"
    else:
        body = ",".join(json.dumps(field) + ":" + value for field, value in zip(fields, operands))
    provider = '{"type":"minecraft:' + provider_name + '",' + body + "}"
    temp = generator.get_temp()
    commands += f"data modify storage {STORAGE_NAME} {temp} set compute default {mode} {provider}\n"
    for snapshot in snapshots:
        commands += f"data remove storage {STORAGE_NAME} {snapshot}\n"
    generator.add_var(temp, temp)
    for value in dict.fromkeys(consumed):
        generator.add_used_temp(value)
    return CometToken("function", temp, token.start_pos, end_pos=token.end_pos,
                      column=token.column, command=commands, line=token.line)
