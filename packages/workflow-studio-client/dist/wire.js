import { StudioRequestError } from "./errors.js";
export function jsonData(value, depth = 0, maxDepth = 24) {
    if (depth > maxDepth)
        throw new StudioRequestError("Studio JSON is too deeply nested.");
    if (value === null || typeof value === "boolean")
        return;
    if (typeof value === "number") {
        if (!Number.isFinite(value) || Math.abs(value) > Number.MAX_SAFE_INTEGER)
            throw new StudioRequestError("Invalid Studio JSON number.");
        return;
    }
    if (typeof value === "string") {
        for (const char of value) {
            const code = char.codePointAt(0);
            if (code >= 0xd800 && code <= 0xdfff)
                throw new StudioRequestError("Invalid Studio JSON string.");
        }
        return;
    }
    if (Array.isArray(value)) {
        if (Object.getPrototypeOf(value) !== Array.prototype ||
            Object.hasOwn(value, "toJSON"))
            throw new StudioRequestError("Studio accepts plain JSON arrays only.");
        if (maxDepth > 24 && Reflect.ownKeys(value).length !== value.length + 1)
            throw new StudioRequestError("Studio accepts plain JSON arrays only.");
        for (let index = 0; index < value.length; index++) {
            const item = Object.getOwnPropertyDescriptor(value, index);
            if (!item || !("value" in item))
                throw new StudioRequestError("Studio accepts plain JSON values only.");
            jsonData(item.value, depth + 1, maxDepth);
        }
        return;
    }
    if (value &&
        typeof value === "object" &&
        [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
        if (maxDepth > 24 && Object.getOwnPropertySymbols(value).length)
            throw new StudioRequestError("Studio accepts plain JSON fields only.");
        for (const [key, item] of Object.entries(Object.getOwnPropertyDescriptors(value))) {
            if (!item.enumerable && key !== "toJSON") {
                if (maxDepth > 24)
                    throw new StudioRequestError("Studio accepts plain JSON fields only.");
                continue;
            }
            if (maxDepth > 24)
                jsonData(key, 0, maxDepth);
            if (["__proto__", "constructor", "prototype"].includes(key))
                throw new StudioRequestError("Reserved Studio JSON field.");
            if (!("value" in item))
                throw new StudioRequestError("Studio accepts plain JSON values only.");
            jsonData(item.value, depth + 1, maxDepth);
        }
        return;
    }
    throw new StudioRequestError("Studio accepts plain JSON data only.");
}
export function reviewTime(value) {
    const parsed = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d+))?(Z|([+-])(\d{2}):(\d{2}))$/.exec(value);
    if (!parsed)
        return undefined;
    const [, day, time, fraction = "", zone, sign, hours, minutes] = parsed;
    if (day.startsWith("0000") || time.startsWith("24"))
        return undefined;
    const utcMilliseconds = Date.parse(`${day}T${time}Z`);
    if (!Number.isFinite(utcMilliseconds) ||
        new Date(utcMilliseconds).toISOString().slice(0, 10) !== day)
        return undefined;
    const hoursOffset = zone === "Z" ? 0 : Number(hours);
    const minutesOffset = zone === "Z" ? 0 : Number(minutes);
    if (hoursOffset > 23 || minutesOffset > 59)
        return undefined;
    const offset = (hoursOffset * 60 + minutesOffset) * (sign === "-" ? -1 : 1);
    return (BigInt(utcMilliseconds - offset * 60000) * 1000n +
        BigInt(fraction.slice(0, 6).padEnd(6, "0")));
}
export function runStatus(status) {
    return (status === "queued" ||
        status === "recovering" ||
        status === "running" ||
        status === "completed" ||
        status === "blocked" ||
        status === "awaiting_review" ||
        status === "rejected");
}
export function isWireTimestamp(value) {
    const timestamp = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])$/;
    return (typeof value === "string" &&
        timestamp.exec(value)?.[0] === value &&
        reviewTime(value) !== undefined);
}
