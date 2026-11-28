// ESM entrypoint for the Node runtime. The implementation lives in guardrail.cjs;
// this file only re-exports it so `import guardrail from ".../guardrail.mjs"` works.
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const guardrail = require('./guardrail.cjs');

export const init = guardrail.init;
export const track = guardrail.track;
export const snapshot = guardrail.snapshot;
export const stop = guardrail.stop;
export const GuardrailError = guardrail.GuardrailError;
export default guardrail;
