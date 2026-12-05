import asyncio


async def work(name: str, d: float) -> str:
    print("start", name)
    await asyncio.sleep(d)
    print("end", name)
    return name


async def main() -> None:
    a = await work("a", 0.01)
    b = await work("b", 0.0)
    print(a + b)
    t = asyncio.create_task(work("t", 0.0))
    print("created")
    r = await t
    print(r)
    rs = await asyncio.gather(work("g1", 0.02), work("g2", 0.0))
    print(len(rs))


asyncio.run(main())
