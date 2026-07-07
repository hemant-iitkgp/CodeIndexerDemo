import math


class Shape:
    """Base class for all geometric shapes."""

    def area(self):
        """Return the area of this shape."""
        raise NotImplementedError

    def perimeter(self):
        """Return the perimeter of this shape."""
        raise NotImplementedError

    def describe(self):
        """Return a human-readable description."""
        return f"{self.__class__.__name__}: area={self.area():.2f}, perimeter={self.perimeter():.2f}"


class Circle(Shape):
    """A circle defined by its radius."""

    def __init__(self, radius: float):
        self.radius = radius

    def area(self):
        return math.pi * self.radius ** 2

    def perimeter(self):
        return 2 * math.pi * self.radius


class Rectangle(Shape):
    """A rectangle defined by width and height."""

    def __init__(self, width: float, height: float):
        self.width = width
        self.height = height

    def area(self):
        return self.width * self.height

    def perimeter(self):
        return 2 * (self.width + self.height)

    def is_square(self):
        """Return True if width equals height."""
        return self.width == self.height
