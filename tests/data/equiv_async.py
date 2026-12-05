import asyncio


async def double(x: int) -> int:
    await asyncio.sleep(0)
    return x * 2


async def total(xs: list[int]) -> int:
    acc = 0
    for x in xs:
        acc += await double(x)
    return acc


async def checked(x: int) -> int:
    if x < 0:
        raise ValueError("negative")
    await asyncio.sleep(0.001)
    return x


async def safe(x: int) -> int:
    try:
        return await checked(x)
    except ValueError:
        return -1


async def chain(x: int) -> int:
    return await checked(await double(x))


def plain(x: int) -> int:
    return x + 1
