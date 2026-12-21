import hashlib
import json
from random import Random

SEED = 120026
SIZES = (1000, 10000, 100000)
RATES = (1, 10, 50)
METHODS = ("snapshot", "delta", "hybrid")
COLUMNS = ["Код товара", "Наименование", "Категория", "Цена", "Количество"]
TYPES = (("Блокнот", "Канцелярия"), ("Фонарь", "Туризм"), ("Мышь", "Электроника"),
         ("Лампа", "Освещение"), ("Рюкзак", "Аксессуары"), ("Термос", "Посуда"))


def initial(size):
    rng = Random(SEED)
    rows = []
    for i in range(size):
        item, category = rng.choice(TYPES)
        rows.append(dict(zip(COLUMNS, (f"P{i + 1:06d}", f"{item} {rng.randrange(100, 1000)}",
                                       category, rng.randint(50, 9000), rng.randint(1, 400)), strict=True)))
    return rows


def changes(size, percent, version):
    rng = Random(SEED + size * 100 + version)
    positions = rng.sample(range(size), size * percent // 100)
    return sorted(positions)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def checksum(rows):
    return hashlib.sha256(encode([COLUMNS, rows]).encode("utf-8")).hexdigest()


if __name__ == "__main__":
    for n in SIZES:
        print(n, checksum(initial(n)))
