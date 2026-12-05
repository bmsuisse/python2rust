import asyncio


async def work(name: str, delay: float) -> str:
    print("start", name)
    await asyncio.sleep(delay)
    print("end", name)
    return name


async def run() -> str:
    a = await asyncio.gather(work("a", 0.02), work("b", 0.01))
    return ",".join(a)


async def seq() -> str:
    x = work("x", 0.0)
    print("created")
    r = await x
    return r


async def main() -> None:
    print(await run())
    print(await seq())


asyncio.run(main())
