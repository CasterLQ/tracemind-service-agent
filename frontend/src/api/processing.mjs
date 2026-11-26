/* Durable job discovery stays server-owned. Writes require explicit user action. */
export function createProcessingClient(request) {
  const pending = new Map();
  return {
    async submit(path, body) {
      const identity = JSON.stringify([path, body ?? null]);
      let key = pending.get(identity);
      if (!key) {
        key = crypto.randomUUID().replaceAll('-', '');
        pending.set(identity, key);
      }
      const result = await request(path, 'POST', body, {'Idempotency-Key': key});
      pending.delete(identity);
      return result;
    },
    async list(kb) {
      return (await request(`/api/v2/knowledge-bases/${kb}/jobs`)).jobs;
    },
    result(kb, job) {
      return request(`/api/v2/knowledge-bases/${kb}/jobs/${job}/result`);
    },
    retry(kb, job) {
      return request(`/api/v2/knowledge-bases/${kb}/jobs/${job}/retry`, 'POST');
    },
    clear() {
      pending.clear();
    },
  };
}
