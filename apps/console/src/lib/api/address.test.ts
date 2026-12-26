// A service's address, by failure mode: an address the run does not have reads as set, and its pages call a service
// that is not there; a real address reads as unset, and its pages show sample data.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { address } from './address.ts';

test('an address that is unset, empty or neither http nor https reads as undefined', () => {
  const unset = [undefined, '', '127.0.0.1:4001', 'ftp://files.example.com'];
  for (const value of unset) assert.equal(address(value), undefined, String(value));
});

test('an http or https address is read as it was given', () => {
  const given = ['http://127.0.0.1:4001', 'https://ops.example.com/api/tools/'];
  for (const value of given) assert.equal(address(value), value);
});
