/* Deterministic types from the frozen R0 OpenAPI, without importing the backend. */
import { readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
const source = await readFile(new URL('../contracts/openapi.json', import.meta.url), 'utf8');
const api = JSON.parse(source);
const literal = value => JSON.stringify(value);
function type(schema) {
  if (!schema || Object.keys(schema).length === 0) return 'unknown';
  if (schema.$ref) return schema.$ref.split('/').at(-1);
  if (schema.const !== undefined) return literal(schema.const);
  if (schema.enum) return schema.enum.map(literal).join(' | ');
  if (schema.anyOf || schema.oneOf) return (schema.anyOf || schema.oneOf).map(type).join(' | ');
  if (schema.allOf) return schema.allOf.map(type).join(' & ');
  if (schema.type === 'array') return `Array<${type(schema.items)}>`;
  if (schema.type === 'object' || schema.properties) {
    const fields = Object.entries(schema.properties || {}).map(([key, value]) => `${literal(key)}${schema.required?.includes(key) ? '' : '?'}: ${type(value)}`);
    if (schema.additionalProperties) fields.push(`[key: string]: ${schema.additionalProperties === true ? 'unknown' : type(schema.additionalProperties)}`);
    return fields.length ? `{ ${fields.join('; ')} }` : 'Record<string, unknown>';
  }
  return ({string:'string', integer:'number', number:'number', boolean:'boolean', null:'null'})[schema.type] || 'unknown';
}
const lines = [`// Generated from contracts/openapi.json; SHA256 ${createHash('sha256').update(source).digest('hex')}`, '// Regenerate with npm run contracts:generate. Nullable fields are not optional unless the schema says so.', ''];
for (const [name, schema] of Object.entries(api.components.schemas).sort(([a], [b]) => a.localeCompare(b))) lines.push(`export type ${name} = ${type(schema)};`);
lines.push('', 'export interface ApiOperations {');
for (const [path, methods] of Object.entries(api.paths)) for (const [method, operation] of Object.entries(methods)) {
  if (!['get','post','put','delete','patch','options','head'].includes(method)) continue;
  const body = Object.values(operation.requestBody?.content || {})[0]?.schema;
  const responses = Object.entries(operation.responses).map(([status, response]) => `${literal(status)}: ${type(Object.values(response.content || {})[0]?.schema)}`);
  lines.push(`  ${literal(method.toUpperCase() + ' ' + path)}: { body: ${type(body)}; responses: { ${responses.join('; ')} } };`);
}
lines.push('}', '');
const output = lines.join('\n'), target = new URL('../src/api/generated.ts', import.meta.url);
if (process.argv.includes('--check')) {
  if (await readFile(target, 'utf8') !== output) throw new Error('API types differ from the frozen contract; regenerate and review.');
} else await writeFile(target, output);
