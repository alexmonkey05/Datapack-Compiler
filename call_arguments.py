"""Capture deferred call arguments before later arguments or parameter writes change them."""

import json

from compute_operations import _may_change_operand
from consts import CNAME, ESCAPED_STRING, STORAGE_NAME, CometToken


def prepare_arguments(generator, arguments, targets=()):
    commands = ""
    operands = []
    snapshots = []
    writes = "".join(f"data modify storage {STORAGE_NAME} {path} set value 0\n" for path in targets)
    for index, argument in enumerate(arguments):
        if argument.type == CNAME:
            generator.is_defined(argument)
        if argument.value == "selector" and argument.type == "minecraft":
            operands.append((None, argument))
            continue
        if isinstance(argument, CometToken):
            commands += argument.command or ""
        path = None
        if argument.value in generator.variables:
            path = generator.variables[argument.value][-1].temp
            later = "".join(item.command or "" for item in arguments[index + 1:]
                            if isinstance(item, CometToken))
            # 인자 평가는 순서대로 하되, 실제 파라미터 쓰기는 모든 평가 뒤에 수행한다.
            # 뒤쪽 인자나 파라미터 교환이 원본을 바꾸는 경우에만 별도 경로에 보관한다.
            if _may_change_operand(path, later + writes):
                snapshot = generator.get_var_temp()
                commands += f"data remove storage {STORAGE_NAME} {snapshot}\n"
                commands += f"data modify storage {STORAGE_NAME} {snapshot} set from storage {STORAGE_NAME} {path}\n"
                snapshots.append(snapshot)
                path = snapshot
        operands.append((path, argument))
    cleanup = "".join(f"data remove storage {STORAGE_NAME} {path}\n" for path in snapshots)
    for argument in arguments:
        generator.add_used_temp(argument.value)
    return commands, operands, cleanup


def bind_arguments(generator, arguments, parameters):
    commands, operands, cleanup = prepare_arguments(
        generator, [node.children[0] for node in arguments],
        targets=[parameter.temp for parameter in parameters])
    for parameter, (path, argument) in zip(parameters, operands):
        if path is not None:
            commands += f"data modify storage {STORAGE_NAME} {parameter.temp} set from storage {STORAGE_NAME} {path}\n"
        else:
            value = (json.dumps(argument.command) if argument.value == "selector"
                     and argument.type == "minecraft" else argument.value)
            commands += f"data modify storage {STORAGE_NAME} {parameter.temp} set value {value}\n"
    return commands + cleanup


def compile_print(generator, items):
    arguments = [node.children[0] for node in items[1].children] if len(items) > 1 else []
    commands, operands, cleanup = prepare_arguments(generator, arguments)
    components = []
    for path, argument in operands:
        if components:
            components.append(" ")
        if path is not None:
            components.append({"nbt": path, "storage": STORAGE_NAME})
        elif argument.value == "selector" and argument.type == "minecraft":
            components.append({"selector": argument.command})
        else:
            value = json.loads(argument.value) if argument.type == ESCAPED_STRING else argument.value
            components.append({"text": value})
    commands += "tellraw @a " + json.dumps(components, separators=(",", ":")) + "\n" + cleanup
    token = items[0]
    return CometToken("function", "print", token.start_pos, end_pos=token.end_pos,
                      column=token.column, command=commands, line=token.line)
