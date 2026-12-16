# Worker setup by language and profile

The [project generator](../../../integration.py) writes the matching guide as
`BACKEND.md` in each exported project. Run its commands from the exported
project directory, where the generator has filled in the SDK version and
included the release contract and consumer lock.

| Runtime | Local synthetic worker | Application worker |
| --- | --- | --- |
| Python 3.12 | [Local setup](../python/BACKEND.md) | [Application setup](../python/APPLICATION.md) |
| Node 24 with TypeScript | [Local setup](../typescript/BACKEND.md) | [Application setup](../typescript/APPLICATION.md) |

For source-based pricing requests, also read the [pricing worker guide](PRICING.md)
for the request reference, retry and result commands.
