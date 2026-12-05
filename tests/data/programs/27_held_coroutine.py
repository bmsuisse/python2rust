import asyncio


async def work(name: str, delay: float) -> str:
    print("start", name)
    await asyncio.sleep(delay)
    print("end", name)
    return name


async def seq() -> str:
    x = work("x", 0.0)
    print("created")
    r = await x
    return r


async def twice() -> str:
    first = work("a", 0.0)
    second = work("b", 0.0)
    return await second + await first


async def main() -> None:
    print(await seq())
    print(await twice())


asyncio.run(main())
