import test from "node:test";
import assert from "node:assert/strict";
import { createSseParser } from "../src/lib/sse.ts";
import { saveChatHistory, loadChatHistory, clearChatStorage } from "../src/lib/chatStorage.ts";
import type { ChatMessage } from "../src/types/api";

test("createSseParser parses incremental chunks split across boundaries", () => {
  const parser = createSseParser();

  // Chunk 1: partial event
  const ev1 = parser.feed('event: token\ndata: {"del');
  assert.deepEqual(ev1, []);

  // Chunk 2: finishes first event and starts second event
  const ev2 = parser.feed('ta":"Hello "}\n\nevent: token\r\ndata: {"delta":"world"}\r\n\r\nevent: comp');
  assert.equal(ev2.length, 2);
  assert.deepEqual(ev2[0], { event: "token", data: '{"delta":"Hello "}' });
  assert.deepEqual(ev2[1], { event: "token", data: '{"delta":"world"}' });

  // Chunk 3: finishes complete event without trailing blank line, then flush
  const ev3 = parser.feed('lete\ndata: {"status":"answered","answer":"Hello world","citations":[]}');
  assert.deepEqual(ev3, []);

  const flushed = parser.flush();
  assert.equal(flushed.length, 1);
  assert.equal(flushed[0].event, "complete");
  assert.deepEqual(JSON.parse(flushed[0].data), {
    status: "answered",
    answer: "Hello world",
    citations: [],
  });
});

test("saveChatHistory strips transient isStreaming flag before persisting", () => {
  const store = new Map<string, string>();
  const prevWindow = globalThis.window;
  (globalThis as unknown as { window: unknown }).window = {
    localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    },
  };

  try {
    const msgs: ChatMessage[] = [
      {
        id: "assistant-1",
        role: "assistant",
        content: "Streamed answer [S1]",
        status: "answered",
        citations: [],
        timestamp: new Date().toISOString(),
        isStreaming: true,
      },
    ];

    saveChatHistory(msgs);
    const loaded = loadChatHistory();
    assert.equal(loaded.length, 1);
    assert.equal(loaded[0].isStreaming, undefined);
    clearChatStorage();
  } finally {
    (globalThis as unknown as { window: unknown }).window = prevWindow;
  }
});

