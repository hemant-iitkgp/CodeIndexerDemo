def add(a, b):
    """Add two numbers."""
    return a + b


def subtract(a, b):
    """Subtract b from a."""
    return a - b


def divide(a, b):
    """Divide a by b, raising ValueError on zero divisor."""
    if b == 0:
        raise ValueError("Cannot divide by zero")
    return a / b


def sum_all(numbers):
    """Sum a list of numbers using repeated addition."""
    result = 0
    for n in numbers:
        result = add(result, n)
    return result


def average(numbers):
    """Compute the arithmetic mean of a list."""
    if not numbers:
        raise ValueError("Cannot average an empty list")
    total = sum_all(numbers)
    return divide(total, len(numbers))


def multiply(a, b):
    "Return the product of two numbers."
    return a * b


# walkthrough marker
