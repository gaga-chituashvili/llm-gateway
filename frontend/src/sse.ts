// Reads an OpenAI-style SSE stream from a fetch Response.
// fetch + ReadableStream instead of EventSource, because EventSource can't POST or send headers.

// the parts of a chat.completion.chunk (or an error event) the console reads
export interface StreamChunk {
  error?: { message: string; code?: string | null };
  choices?: { delta?: { content?: string | null } }[];
}

export type StreamEvent = { done: true } | { done: false; data: StreamChunk };

export async function* readSSE(
  response: Response,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  if (!response.body) throw new Error("The response has no body to stream");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      if (signal?.aborted) return;
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

      // events are separated by a blank line
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const raw = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        for (const line of raw.split("\n")) {
          if (!line.startsWith("data:")) continue;
          const data = line.slice(5).trim();
          if (data === "[DONE]") {
            yield { done: true };
            return;
          }
          try {
            yield { done: false, data: JSON.parse(data) };
          } catch {
            // ignore a malformed line instead of breaking the whole answer
          }
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}
