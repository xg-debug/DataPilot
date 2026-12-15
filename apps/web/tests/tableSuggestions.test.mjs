import {test} from 'node:test';
import assert from 'node:assert/strict';
import {suggestTables} from '../src/components/tableSuggestions.ts';

const table = (name, ...targets) => ({
  name, foreign_keys: targets.map(target_table => ({target_table})),
});
const scope = new Set(['plans']);
test('Suggest intermediate tables in either FK direction, excluding active tables', () => {
  const options = suggestTables([
    table('plans'), table('days', 'plans'), {...table('activities','days'), columns:[{comment:'活动费用'}]},
  ], scope, ['费用']);
  assert.deepEqual(options.map(o => o.value), ['activities', 'days']);
  assert.deepEqual(options[0].route, ['plans','days','activities']);
});
test('Do not choose between equally short routes or assume missing links', () => {
  const options = suggestTables([
    table('plans','creator','reviewer'), table('creator','users'), table('reviewer','users'),
    table('users'), table('unrelated','missing'),
  ], scope, ['users']);
  assert.deepEqual(options[0].route, []);
  assert.deepEqual(options.find(o => o.value === 'unrelated').route, []);
});
