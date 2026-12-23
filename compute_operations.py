"""Minecraft 26.3 integer arithmetic command generation."""

import json
import re

from consts import CNAME, STORAGE_NAME, CometToken


def _may_change_operand(path, commands):
    if not commands:
        return False
    # 함수/매크로의 쓰기 대상은 이 위치에서 확정할 수 없으므로 보수적으로 보관한다.
    if "function " in commands or "$(" in commands or f"data merge storage {STORAGE_NAME} " in commands:
        return True
    # 부모/자식 NBT는 같은 슬롯을 공유하며, 동적 인덱스 변수도 읽기 의존성이다.
    dependencies = [path] + ["data." + name for name in re.findall(r"\$\(([^)]+)\)", path)]
    roots = {".".join(item.split("[", 1)[0].split(".")[:2]) for item in dependencies}
    writes = re.findall(
        rf"(?:data (?:modify|remove)|store (?:result|success)) storage {re.escape(STORAGE_NAME)} (\S+)",
        commands)
    for target in writes:
        root = re.match(r"(?:data|temp)\.[A-Za-z0-9_]+", target)
        if root is None or root[0] in roots:
            return True
    return False


def integer_constant(value):
    try:
        literal = int(value.removesuffix("b"))
        valid_byte = not value.endswith("b") or -128 <= literal <= 127
        if valid_byte and -2147483648 <= literal <= 2147483647:
            return literal
    except ValueError:
        pass
    return None


def compute_operator(generator, items, operator, *, left_temp=None, left_snapshot=None):
    commands = ""
    operands = []
    paths = []
    for index, item in enumerate(items):
        if item.type == CNAME:
            generator.is_defined(item)
        if item.value not in generator.variables:
            literal = integer_constant(item.value)
            if literal is not None:
                operands.append(literal)
                continue

        path, setup = generator.to_storage(item, temp=left_temp if index == 0 else None)
        commands += setup
        paths.append(path)
        later_commands = "".join(later.command or "" for later in items[index + 1:]
                                 if isinstance(later, CometToken))
        # 정수 상수는 provider에 직접 넣고, 비정수 리터럴은 기존 정수 변환을 유지한다.
        if item.value not in generator.variables or _may_change_operand(path, later_commands):
            snapshot = left_snapshot if index == 0 and left_snapshot is not None else generator.get_temp()
            commands += (
                f"execute store result storage {STORAGE_NAME} {snapshot} int 1 "
                f"run data get storage {STORAGE_NAME} {path}\n"
            )
            paths.append(snapshot)
            path = snapshot
        operands.append({"type": "minecraft:storage", "storage": STORAGE_NAME, "path": path})

    # Scoreboard division/modulo floor negative values instead of truncating to zero.
    provider = {"type": "minecraft:" + {
        "+": "add", "-": "sub", "*": "mul", "/": "floor_div", "%": "floor_mod",
    }[operator]}
    if operator in ("+", "*"):
        provider["inputs"] = operands
    else:
        provider.update(left=operands[0], right=operands[1])
    # 미리 예약한 미사용 슬롯은 오른쪽 선행 명령이 끝난 뒤 결과 저장에 재사용할 수 있다.
    for reserved in (left_temp, left_snapshot):
        if reserved is not None and reserved not in paths:
            generator.add_used_temp(reserved)
    temp = generator.get_temp()
    commands += (
        f"data modify storage {STORAGE_NAME} {temp} set compute default integer "
        f"{json.dumps(provider, separators=(',', ':'))}\n"
    )
    generator.add_var(temp, temp)
    for path in dict.fromkeys(paths + [item.value for item in items]):
        generator.add_used_temp(path)
    return CometToken("operator", temp, items[0].start_pos,
                      end_pos=items[1].end_pos, column=items[0].column,
                      command=commands, line=items[0].line)
