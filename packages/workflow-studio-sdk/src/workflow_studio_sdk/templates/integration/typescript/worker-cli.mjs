export async function verifyLock() {
  const source = readFileSync(
    new URL("./release-contract.json", import.meta.url),
  );
  if (!source.equals(Buffer.from(releaseContractJson, "utf8")))
    throw new Error("The contract bytes differ from the generated client.");
  const lock = readFileSync(
    new URL("./consumer-lock.json", import.meta.url),
    "utf8",
  );
  await validateReleaseLock(lock, releaseContractJson, {
    generatorVersion: manifest.generator_version,
  });
}

async function readStdinCode() {
  const lines = createInterface({ input: process.stdin });
  let code;
  try {
    for await (const line of lines) {
      code = line.trim();
      break;
    }
  } finally {
    lines.close();
  }
  return code;
}

export async function main(
  args = process.argv.slice(2),
  {
    readCode = readStdinCode,
    openClient = (origin) => new Client(createLoopbackTransport(origin)),
  } = {},
) {
  const { values, positionals } = parseArgs({
    args,
    options: {
      origin: { type: "string" },
      database: { type: "string" },
      caller: { type: "string" },
      key: { type: "string" },
      input: { type: "string" },
      consumer: { type: "string" },
      limit: { type: "string" },
      application: { type: "boolean", default: DEFAULT_APPLICATION_PROFILE },
      "allow-insecure-loopback": { type: "boolean" },
      help: { type: "boolean" },
    },
    allowPositionals: true,
  });
  const [action] = positionals;
  if (values.help) {
    console.log("node worker.mjs check-lock | --origin ORIGIN check-release");
    console.log(
      "node worker.mjs --origin ORIGIN --database FILE [--application --caller NAME] submit|inspect|recover|replay|give-up|consume --key KEY [--input FILE]",
    );
    if (eventActions.length)
      console.log(
        "Use events or reconcile-events with --key KEY --consumer NAME.",
      );
    return;
  }
  await verifyLock();
  if (action === "check-lock" && positionals.length === 1)
    return { state: "verified", release_id: manifest.release_id };
  const eventAction = eventActions.includes(action);
  const check = action === "check-release";
  if (
    positionals.length !== 1 ||
    (!check &&
      !eventAction &&
      ![
        "submit",
        "inspect",
        "recover",
        "replay",
        "give-up",
        "consume",
      ].includes(action)) ||
    !values.origin ||
    (!check &&
      (!values.database ||
        !values.key ||
        (values.application && !values.caller))) ||
    (action === "submit") !== Boolean(values.input) ||
    eventAction !== Boolean(values.consumer) ||
    (values["allow-insecure-loopback"] && !values.application) ||
    (values.limit !== undefined &&
      (action !== "events" || !/^(?:[1-9][0-9]?|100)$/.test(values.limit)))
  )
    throw new Error("Use --help for the worker arguments.");
  const code = await readCode();
  if (!code || code.length > (values.application ? 16384 : 512))
    throw new Error(
      "Supply one application token or synthetic access code on standard input.",
    );
  const inputs = values.input
    ? JSON.parse(readFileSync(values.input, "utf8"))
    : undefined;
  const client = values.application
    ? Client.application(values.origin, {
        token: () => code,
        allowInsecureLoopback: values["allow-insecure-loopback"],
      })
    : openClient(values.origin);
  try {
    if (!values.application) {
      await client.connect();
      await client.signInFixture(code);
    }
    const workflow = bind(client);
    if (check) return await workflow.checkRelease();
    const store = new Store(values.database, {
      environment: values.origin,
      caller: values.caller ?? "fixture",
    });
    try {
      return await execute(workflow, store, action, values.key, inputs, {
        lookup: (key) => client.getRequestStatus(key),
        consumer: values.consumer,
        limit: values.limit === undefined ? 25 : Number(values.limit),
      });
    } finally {
      store.close();
    }
  } finally {
    client.close();
  }
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  try {
    const result = await main();
    if (result) console.log(JSON.stringify(result));
  } catch (error) {
    if (error instanceof StudioRequestError) {
      console.error(
        JSON.stringify({ error: error.code, outcome: error.outcome }),
      );
    } else {
      console.error(
        "Worker could not read or update its configuration or intent.",
      );
    }
    process.exitCode = 1;
  }
}
