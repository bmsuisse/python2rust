import asyncio


async def fetch(n: int) -> int:
    await asyncio.sleep(0)
    return n


def runner(n: int) -> int:
    return n + 1
