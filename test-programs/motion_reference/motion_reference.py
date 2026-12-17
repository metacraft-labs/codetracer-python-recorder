# The motion reference program: one corner case of a debugger's stepping
# motions per phase, called from main() in a fixed order. Ports to other
# languages keep the same phases, the same calls and the same marker ids.
#
# A trailing marker comment names a line the motion tests assert on, so the
# tests never hard-code line numbers. A port renames nothing: a test that
# looks for a marker and does not find it fails.
from motion_helper import helper_scale  # @m:import_helper


# C4: a leaf function with a one-line body.
def leaf(value):  # @m:leaf_def
    return value + 1  # @m:leaf_return


# C2: a simple call.
def simple(value):  # @m:simple_def
    doubled = value * 2  # @m:simple_body
    return doubled  # @m:simple_return


# C3: three frames deep.
def inner(value):  # @m:inner_def
    return value * 3  # @m:inner_return


def middle(value):  # @m:middle_def
    tripled = inner(value)  # @m:middle_call_inner
    return tripled + 1  # @m:middle_return


def outer(value):  # @m:outer_def
    result = middle(value)  # @m:outer_call_middle
    return result + 10  # @m:outer_return


# C5: sibling calls and a call whose arguments are calls.
def left(value):  # @m:left_def
    return value - 1  # @m:left_return


def right(value):  # @m:right_def
    return value + 1  # @m:right_return


def combine(a, b):  # @m:combine_def
    return a * b  # @m:combine_return


# C6: direct and mutual recursion.
def fact(n):  # @m:fact_def
    if n <= 1:  # @m:fact_base_test
        return 1  # @m:fact_base_return
    return n * fact(n - 1)  # @m:fact_recurse


def is_even(n):  # @m:even_def
    if n == 0:  # @m:even_base_test
        return True  # @m:even_base_return
    return is_odd(n - 1)  # @m:even_recurse


def is_odd(n):  # @m:odd_def
    if n == 0:  # @m:odd_base_test
        return False  # @m:odd_base_return
    return is_even(n - 1)  # @m:odd_recurse


# C7: an early return and a branch that is never taken.
def classify(value):  # @m:classify_def
    if value < 0:  # @m:classify_negative_test
        return "negative"  # @m:classify_early_return
    if value == 0:  # @m:classify_zero_test
        return "zero"  # @m:classify_zero_return
    return "positive"  # @m:classify_final_return


# C9: a helper that calls the function it is given.
def apply_twice(fn, value):  # @m:apply_def
    once = fn(value)  # @m:apply_first_call
    return fn(once)  # @m:apply_second_call


# C10: an exception raised two frames below the handler.
def deep_throw(value):  # @m:deep_throw_def
    raise ValueError(value)  # @m:deep_throw_raise


def mid_pass(value):  # @m:mid_pass_def
    deep_throw(value)  # @m:mid_pass_call
    return value  # @m:mid_pass_unreached


def catch_site(value):  # @m:catch_site_def
    try:  # @m:catch_try
        mid_pass(value)  # @m:catch_call
        return "no error"  # @m:catch_unreached
    except ValueError:  # @m:catch_except
        return "caught"  # @m:catch_handler


def phase_straight_line():  # @m:phase_straight_def
    # C1: straight-line statements.
    a = 1  # @m:straight_a
    b = a + 2  # @m:straight_b
    c = a + b  # @m:straight_c
    return c  # @m:straight_return


def phase_calls():  # @m:phase_calls_def
    # C2, C4: a simple call and a leaf call.
    before = 5  # @m:call_before
    s = simple(before)  # @m:call_simple
    after = s + 1  # @m:after_simple
    lv = leaf(after)  # @m:call_leaf
    return lv  # @m:after_leaf


def phase_nested():  # @m:phase_nested_def
    # C3: outer -> middle -> inner.
    n = outer(2)  # @m:call_outer
    return n  # @m:after_outer


def phase_siblings():  # @m:phase_siblings_def
    # C5: left() and right() run before combine() on the same line.
    product = combine(left(4), right(4))  # @m:call_combine
    return product  # @m:after_combine


def phase_recursion():  # @m:phase_recursion_def
    # C6: fact(3) recurses twice; is_even(3) alternates with is_odd.
    f = fact(3)  # @m:call_fact
    parity = is_even(3)  # @m:call_even
    return f, parity  # @m:after_recursion


def phase_branches():  # @m:phase_branches_def
    # C7: one early return, one fall-through.
    first = classify(-1)  # @m:call_classify_negative
    second = classify(7)  # @m:call_classify_positive
    return first, second  # @m:after_classify


def phase_loops():  # @m:phase_loops_def
    # C8: continue, break, a nested loop and a loop that never runs.
    total = 0  # @m:loop_init
    for i in range(5):  # @m:loop_head
        if i == 1:  # @m:loop_continue_test
            continue  # @m:loop_continue
        if i == 3:  # @m:loop_break_test
            break  # @m:loop_break
        total += i  # @m:loop_body
    for row in range(2):  # @m:nested_outer_head
        for col in range(2):  # @m:nested_inner_head
            total += row * col  # @m:nested_body
    for _ in range(0):  # @m:zero_loop_head
        total += 100  # @m:zero_loop_body
    return total  # @m:after_loops


def phase_closures():  # @m:phase_closures_def
    # C9: a lambda passed to a helper that calls it twice.
    offset = 3  # @m:closure_capture
    add = lambda v: v + offset  # @m:closure_body
    result = apply_twice(add, 1)  # @m:call_apply
    return result  # @m:after_apply


def phase_exceptions():  # @m:phase_exceptions_def
    # C10: the exception unwinds deep_throw and mid_pass into catch_site.
    outcome = catch_site(9)  # @m:call_catch_site
    return outcome  # @m:after_catch_site


def phase_multi_file():  # @m:phase_multi_file_def
    # C11: a call into another file.
    scaled = helper_scale(6)  # @m:call_helper
    return scaled  # @m:after_helper


def phase_same_line():  # @m:phase_same_line_def
    # C12: three statements on one line.
    x = 1; y = x + 1; z = x + y  # @m:same_line
    return z  # @m:after_same_line


def main():  # @m:main_def
    phase_straight_line()  # @m:main_straight
    phase_calls()  # @m:main_calls
    phase_nested()  # @m:main_nested
    phase_siblings()  # @m:main_siblings
    phase_recursion()  # @m:main_recursion
    phase_branches()  # @m:main_branches
    phase_loops()  # @m:main_loops
    phase_closures()  # @m:main_closures
    phase_exceptions()  # @m:main_exceptions
    phase_multi_file()  # @m:main_multi_file
    phase_same_line()  # @m:main_same_line
    print("done")  # @m:main_last


main()  # @m:program_entry
