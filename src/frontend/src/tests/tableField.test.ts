import { describe, expect, it } from 'vitest';

import {
  valuesUsedInOtherRows,
  buildRowEntries,
  normalizeOrderedValue,
  summarizeRow,
} from '../components/settings/fields/TableField';
import type { TableFieldColumn } from '../types/settings';

describe('TableField row entries', () => {
  it('keeps keys stable when controlled row values are replaced', () => {
    const rowIds = ['row-0'];

    const [firstEntry] = buildRowEntries([{ url: 'https://example.com' }], rowIds);
    const [secondEntry] = buildRowEntries([{ url: 'https://example.com/changed' }], rowIds);

    expect(secondEntry.key).toBe(firstEntry.key);
  });

  it('keeps remaining row keys when a row is removed', () => {
    const rowIds = ['row-0', 'row-1'];

    const initialEntries = buildRowEntries(
      [{ url: 'https://one.test' }, { url: 'https://two.test' }],
      rowIds,
    );
    const remainingIds = rowIds.filter((_, index) => index !== 0);
    const [remainingEntry] = buildRowEntries([{ url: 'https://two.test' }], remainingIds);

    expect(initialEntries[0].key).not.toBe(initialEntries[1].key);
    expect(remainingEntry.key).toBe(initialEntries[1].key);
  });
});

describe('TableField ordered list column', () => {
  it('keeps the saved order', () => {
    expect(
      normalizeOrderedValue([
        { id: 'cbr', enabled: true },
        { id: 'cbz', enabled: true },
      ]),
    ).toEqual([
      { id: 'cbr', enabled: true },
      { id: 'cbz', enabled: true },
    ]);
  });

  it('keeps unticked items in place', () => {
    expect(
      normalizeOrderedValue([
        { id: 'pdf', enabled: false },
        { id: 'cbz', enabled: true },
      ]),
    ).toEqual([
      { id: 'pdf', enabled: false },
      { id: 'cbz', enabled: true },
    ]);
  });

  it('treats a missing enabled flag as off', () => {
    expect(normalizeOrderedValue([{ id: 'cbz' }])).toEqual([{ id: 'cbz', enabled: false }]);
  });

  it('drops entries that are not items and repeated ids', () => {
    expect(
      normalizeOrderedValue([
        'cbz',
        null,
        { id: 5 },
        { id: 'cbz', enabled: true },
        { id: 'cbz', enabled: false },
      ]),
    ).toEqual([{ id: 'cbz', enabled: true }]);
  });

  it.each([undefined, null, '', 'cbz', {}])('reads %p as an empty list', (value) => {
    expect(normalizeOrderedValue(value)).toEqual([]);
  });
});

describe('TableField row summary', () => {
  const columns: TableFieldColumn[] = [
    {
      key: 'categories',
      label: 'Categories',
      type: 'multiselect',
      options: [
        { value: 'graphic_novel', label: 'Graphic Novel' },
        { value: 'light_novel', label: 'Light Novel' },
      ],
    },
    {
      key: 'formats',
      label: 'Formats',
      type: 'orderedlist',
      options: [
        { value: 'epub', label: 'EPUB' },
        { value: 'cbz', label: 'CBZ' },
        { value: 'cbr', label: 'CBR' },
      ],
    },
  ];

  it('summarises categories and the ticked formats in their saved order', () => {
    expect(
      summarizeRow(
        {
          categories: ['light_novel', 'graphic_novel'],
          formats: [
            { id: 'epub', enabled: false },
            { id: 'cbr', enabled: true },
            { id: 'cbz', enabled: true },
          ],
        },
        columns,
      ),
    ).toBe('Graphic Novel, Light Novel · CBR, CBZ');
  });

  it('skips a column with nothing chosen', () => {
    expect(summarizeRow({ categories: ['graphic_novel'], formats: [] }, columns)).toBe(
      'Graphic Novel',
    );
  });

  it('is empty for a blank row', () => {
    expect(
      summarizeRow({ categories: [], formats: [{ id: 'cbz', enabled: false }] }, columns),
    ).toBe('');
  });

  it('falls back to the raw id when an option is gone', () => {
    expect(
      summarizeRow({ categories: ['manga'], formats: [{ id: 'cb7', enabled: true }] }, columns),
    ).toBe('manga · cb7');
  });

  it('never shows a password cell', () => {
    expect(
      summarizeRow({ host: 'qbittorrent', secret: 'hunter2' }, [
        {
          key: 'host',
          label: 'Client',
          type: 'select',
          options: [{ value: 'qbittorrent', label: 'qBittorrent' }],
        },
        { key: 'secret', label: 'Password', type: 'password' },
      ]),
    ).toBe('qBittorrent');
  });

  it('shows text, and a checkbox by its label only when ticked', () => {
    const cols: TableFieldColumn[] = [
      { key: 'path', label: 'Path', type: 'path' },
      { key: 'on', label: 'Enabled', type: 'checkbox' },
    ];
    expect(summarizeRow({ path: ' /books ', on: true }, cols)).toBe('/books · Enabled');
    expect(summarizeRow({ path: '/books', on: false }, cols)).toBe('/books');
  });
});

describe('TableField values unique across rows', () => {
  const rows = [
    { categories: ['graphic_novel', 'manga'], name: 'a' },
    { categories: ['fiction'], name: 'b' },
    { categories: ['manga', 'poetry'], name: 'c' },
  ];

  it('reports the values other rows hold and not the rows own', () => {
    expect(valuesUsedInOtherRows(rows, 1, 'categories')).toEqual(
      new Set(['graphic_novel', 'manga', 'poetry']),
    );
    expect(valuesUsedInOtherRows(rows, 0, 'categories')).toEqual(
      new Set(['fiction', 'manga', 'poetry']),
    );
  });

  it('reads a single string from a select column as well as an array', () => {
    const selectRows = [{ mode: 'a' }, { mode: 'b' }, { mode: '' }];
    expect(valuesUsedInOtherRows(selectRows, 2, 'mode')).toEqual(new Set(['a', 'b']));
  });

  it('reports nothing for a table with one row', () => {
    expect(valuesUsedInOtherRows([rows[0]], 0, 'categories').size).toBe(0);
  });

  it('ignores cells that are not a string or a list', () => {
    const odd = [{ categories: null }, { categories: 7 }, { categories: ['manga'] }];
    expect(valuesUsedInOtherRows(odd, 2, 'categories').size).toBe(0);
  });
});
