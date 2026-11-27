import assert from "node:assert/strict";
import { test } from "node:test";

import { isBackendReady, sendChatMessageStream } from "../lib/api.ts";

const encoder = new TextEncoder();
const final = 'event: final\ndata: {"response":"Đã kiểm chứng","citations":[]}\n\n';

function streamResponse(chunks) {
  return new Response(new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  }), { headers: { "Content-Type": "text/event-stream" } });
}

test("chat reads split stream frames and returns the verified response after done", async (t) => {
  t.mock.method(globalThis, "fetch", async () => streamResponse([
    'event: status\r\ndata: {"stage":"started"}\r\n\r',
    '\n' + final + 'event: done\ndata: {"ok":true}\n\n',
  ]));
  const events = [];

  const result = await sendChatMessageStream("Câu hỏi", (event) => events.push(event.type));

  assert.equal(result.response, "Đã kiểm chứng");
  assert.deepEqual(events, ["status", "final", "done"]);
});

test("chat surfaces the event code even when the error message is generic", async (t) => {
  t.mock.method(globalThis, "fetch", async () => streamResponse([
    'event: error\ndata: {"code":"provider_unavailable","message":"Thử lại sau"}\n\n',
  ]));

  await assert.rejects(sendChatMessageStream("Câu hỏi", () => {}), {
    name: "ChatStreamError",
    code: "provider_unavailable",
    message: "Thử lại sau",
  });
});

test("chat reports interruption when the stream closes before done", async (t) => {
  t.mock.method(globalThis, "fetch", async () => streamResponse([final]));

  await assert.rejects(sendChatMessageStream("Câu hỏi", () => {}), {
    name: "ChatStreamError",
    code: "stream_interrupted",
  });
});

test("chat reports interruption when the connection drops during streaming", async (t) => {
  t.mock.method(globalThis, "fetch", async () => new Response(new ReadableStream({
    start(controller) {
      controller.error(new TypeError("Network connection lost"));
    },
  })));

  await assert.rejects(sendChatMessageStream("Câu hỏi", () => {}), {
    name: "ChatStreamError",
    code: "stream_interrupted",
  });
});

test("readiness uses /ready and returns false on a degraded backend", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 503 }));

  assert.equal(await isBackendReady(), false);
  assert.equal(new URL(fetch.mock.calls[0].arguments[0]).pathname, "/ready");
  fetch.mock.mockImplementation(async () => new Response(null, { status: 200 }));
  assert.equal(await isBackendReady(), true);
});
