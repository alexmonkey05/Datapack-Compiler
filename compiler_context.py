"""State boundaries for top-down compilation of functions, loops and comparisons."""

from contextlib import contextmanager

from consts import SCOREBOARD_NAME, CometToken
from compute_expressions import compile_compute_expression


SCORE_OPERATORS = {
    "add": ("+", True), "sub": ("-", True), "mul": ("*", True),
    "div": ("/", True), "mod": ("%", True),
    "bigger_equal": (">=", False), "smaller_equal": ("<=", False),
    "smaller": ("<", False), "bigger": (">", False),
}


def compile_score_expression(generator, tree):
    operator, assignment = SCORE_OPERATORS[tree.data]
    if generator.version >= 260300 and assignment:
        return compile_compute_expression(generator, tree)
    temp = generator.get_temp()
    items = [generator.visit(child) for child in tree.children]
    return generator.score_operator(items, operator, assignment, temp=temp)


def compile_equality(generator, tree, is_equal):
    # 왼쪽 복사본은 오른쪽 선행 명령 전체가 끝날 때까지 살아 있어야 한다.
    temp = generator.get_temp()
    items = [generator.visit(child) for child in tree.children]
    return generator.equality_operator(items, is_equal, temp=temp)


def compile_logic(generator, tree, is_and):
    left = generator.visit(tree.children[0])
    # 오른쪽을 방문하기 전에 왼쪽 보관 슬롯을 확보해 중간 계산과 겹치지 않게 한다.
    left_temp = generator.get_temp()
    right = generator.visit(tree.children[1])
    if not (isinstance(right, CometToken) and right.command):
        generator.add_used_temp(left_temp)
        left_temp = None
    method = generator.and_operation if is_and else generator.or_operation
    return method([left, right], left_temp=left_temp)


@contextmanager
def function_context(generator, filename):
    fields = ("current_file", "used_temp", "used_return", "used_break", "return_filenames")
    saved = {name: getattr(generator, name) for name in fields}
    generator.current_file = filename
    # 호출자 값을 피호출자의 임시값으로 덮어쓰지 않도록 함수 간에는 풀을 공유하지 않는다.
    generator.used_temp = []
    generator.used_return = {}
    generator.used_break = []
    generator.return_filenames = []
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(generator, name, value)


def compile_condition_function(generator, block):
    filename = generator.make_dump_function()
    with function_context(generator, filename):
        generator.write("\n")
        generator.visit_block(block)
        generator.finalize_returns()
    name = filename[:-11]
    if generator.is_module:
        name = f"{generator.module_name}/{name}"
    command = f"{generator.namespace}:{name}"
    return CometToken("execute_if", command, command=command)


def compile_while(generator, tree):
    enclosing_breaks = generator.used_break
    generator.used_break = []
    try:
        result = generator.build_if_statement(tree, True)
        loop_breaks = generator.used_break
    finally:
        generator.used_break = enclosing_breaks
    # top-down에서는 본문을 방문한 뒤에야 이 반복문의 break 플래그를 알 수 있다.
    resets = "".join(f"scoreboard players reset #{path} {SCOREBOARD_NAME}\n" for path in loop_breaks)
    result.command = resets + result.command
    for path in loop_breaks:
        generator.add_used_temp(path)
    return result
