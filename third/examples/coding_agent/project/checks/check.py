"""Is a file repaired? python checks/check.py prices"""
import importlib
import sys

sys.path.insert(0, ".")
RIGHT = {
    'prices': 'total([100, 100], 10) == 180 and total([50], 0) == 50 and total([], 5) == 0',
    'names': "initials('ada king lovelace') == 'AKL' and initials('Plato') == 'P' and initials('alan turing') == 'AT'",
    'dates': 'not is_leap(1900) and is_leap(2000) and is_leap(2024) and not is_leap(2023)',
    'stock': "low({'pen': 2, 'cup': 1, 'ink': 5}, 5) == ['cup', 'pen'] and low({'a': 3}, 3) == []",
    'words': "longest('one two six') == 'one' and longest('a bbb cc') == 'bbb' and longest('') == ''",
    'average': 'average([1, 2]) == 1.5 and average([]) is None and average([4]) == 4',
    'temperature': 'to_celsius(212) == 100 and to_celsius(32) == 0 and to_celsius(100) == 37.8',
    'pages': 'pages(11, 5) == 3 and pages(10, 5) == 2 and pages(0, 5) == 0',
    'emails': "domain('Ann@Shop.COM') == 'shop.com' and domain('x@y.org') == 'y.org'",
    'cart': "add('tea') == ['tea'] and add('milk') == ['milk'] and add('b', ['a']) == ['a', 'b']",
    'scores': 'top([3, 9, 5], 2) == [9, 5] and top([1], 3) == [1]',
    'clock': 'add_minutes(23, 50, 20) == (0, 10) and add_minutes(10, 0, 5) == (10, 5) and add_minutes(1, 0, 1440) == (1, 0)',
    'unique': "unique([3, 1, 3, 2]) == [3, 1, 2] and unique(['b', 'a', 'b']) == ['b', 'a']",
    'vowels': "vowels('APPLE') == 2 and vowels('sky') == 0 and vowels('Idea') == 3",
    'money': "parse('$1,250.50') == 1250.5 and parse('3') == 3 and parse('$1,000,000') == 1000000",
    'ranges': 'between(1, 3) == [1, 2, 3] and between(5, 5) == [5]',
}
name = sys.argv[1]
sys.exit(0 if eval(RIGHT[name], vars(importlib.import_module(name))) else f"{name}.py does not do what was asked")
