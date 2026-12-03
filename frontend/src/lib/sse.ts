/**
 * Incremental Server-Sent Events (SSE) parser supporting events split across network chunks.
 */

export interface ParsedSseEvent {
  event: string;
  data: string;
}

export interface SseStreamParser {
  feed(chunk: string): ParsedSseEvent[];
  flush(): ParsedSseEvent[];
}

function parseEventBlock(block: string): ParsedSseEvent | null {
  const lines = block.split(/\r?\n/);
  let eventName = "message";
  const dataLines: string[] = [];

  for (const line of lines) {
    if (!line || line.startsWith(":")) {
      continue;
    }
    const colonIdx = line.indexOf(":");
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    let value = colonIdx === -1 ? "" : line.slice(colonIdx + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }

    if (field === "event") {
      eventName = value || "message";
    } else if (field === "data") {
      dataLines.push(value);
    }
  }

  if (dataLines.length === 0) {
    return null;
  }

  return {
    event: eventName,
    data: dataLines.join("\n"),
  };
}

export function createSseParser(): SseStreamParser {
  let buffer = "";

  const extractEvents = (flushRemaining: boolean): ParsedSseEvent[] => {
    const normalized = buffer.replace(/\r\n/g, "\n");
    const parts = normalized.split("\n\n");

    if (flushRemaining) {
      buffer = "";
      return parts
        .map((part) => parseEventBlock(part))
        .filter((ev): ev is ParsedSseEvent => ev !== null);
    }

    buffer = parts.pop() ?? "";
    return parts
      .map((part) => parseEventBlock(part))
      .filter((ev): ev is ParsedSseEvent => ev !== null);
  };

  return {
    feed(chunk: string): ParsedSseEvent[] {
      buffer += chunk;
      return extractEvents(false);
    },
    flush(): ParsedSseEvent[] {
      if (!buffer.trim()) {
        buffer = "";
        return [];
      }
      return extractEvents(true);
    },
  };
}

