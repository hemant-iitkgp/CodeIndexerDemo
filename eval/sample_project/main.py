from shapes import Circle, Rectangle
from calculator import average


def run_demo():
    """Instantiate shapes and print stats."""
    shapes = [Circle(5), Rectangle(4, 6), Rectangle(3, 3)]

    for shape in shapes:
        print(shape.describe())

    areas = [shape.area() for shape in shapes]
    avg_area = average(areas)
    print(f"\nAverage area: {avg_area:.2f}")


if __name__ == "__main__":
    run_demo()
