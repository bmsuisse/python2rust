import asyncio


async def work(name: str) -> str:
    print("run", name)
    return name


async def main() -> None:
    c = work("x")
    print("before await")
    r = await c
    print(r)


asyncio.run(main())
