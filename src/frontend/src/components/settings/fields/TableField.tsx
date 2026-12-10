import type { CSSProperties } from 'react';
import { useMemo, useRef, useState } from 'react';

import { useDependencyEffect } from '../../../hooks/useMountEffect';
import type {
  MultiSelectFieldConfig,
  OrderableListFieldConfig,
  OrderableListItem,
  TableFieldConfig,
  TableFieldColumn,
} from '../../../types/settings';
import { DropdownList } from '../../DropdownList';
import { MultiSelectField } from './MultiSelectField';
import { OrderableListField } from './OrderableListField';

interface TableFieldProps {
  field: TableFieldConfig;
  value: Record<string, unknown>[];
  onChange: (value: Record<string, unknown>[]) => void;
  disabled?: boolean;
}

function toPrimitiveString(value: unknown): string {
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return '';
}

function toOptionalPrimitiveString(value: unknown): string | undefined {
  if (value === undefined || value === null || value === '') {
    return undefined;
  }

  const normalizedValue = toPrimitiveString(value);
  return normalizedValue || undefined;
}

function defaultCellValue(column: TableFieldColumn): unknown {
  if (column.defaultValue !== undefined) {
    return column.defaultValue;
  }
  if (column.type === 'multiselect' || column.type === 'orderedlist') {
    return [];
  }
  if (column.type === 'checkbox') {
    return false;
  }
  return '';
}

function normalizeMultiValue(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value
      .map((entry) => toPrimitiveString(entry).trim())
      .filter((entry) => entry.length > 0);
  }
  if (typeof value === 'string') {
    const normalized = value.trim();
    return normalized ? [normalized] : [];
  }
  return [];
}

// Unlike a multiselect, an ordered list keeps unticked items: their place in the order is saved too.
export function normalizeOrderedValue(value: unknown): OrderableListItem[] {
  if (!Array.isArray(value)) {
    return [];
  }

  const seen = new Set<string>();
  const items: OrderableListItem[] = [];
  for (const entry of value as unknown[]) {
    if (typeof entry !== 'object' || entry === null || !('id' in entry)) {
      continue;
    }
    const { id } = entry;
    if (typeof id !== 'string' || seen.has(id)) {
      continue;
    }
    seen.add(id);
    items.push({ id, enabled: 'enabled' in entry && Boolean(entry.enabled) });
  }
  return items;
}

// Values another row already holds in this column, for columns where each value may be used once.
export function valuesUsedInOtherRows(
  rows: Record<string, unknown>[],
  rowIndex: number,
  columnKey: string,
): Set<string> {
  const used = new Set<string>();
  rows.forEach((row, index) => {
    if (index !== rowIndex) {
      normalizeMultiValue(row[columnKey]).forEach((entry) => used.add(entry));
    }
  });
  return used;
}

export function buildRowEntries(rows: Record<string, unknown>[], rowIds: string[]) {
  return rows.map((row, index) => {
    return { row, key: rowIds[index] ?? `untracked-${index}` };
  });
}

function optionLabel(column: TableFieldColumn, id: string): string {
  return column.options?.find((opt) => opt.value === id)?.label ?? id;
}

// One line describing a saved row, so a collapsed row still says what it holds.
export function summarizeRow(row: Record<string, unknown>, columns: TableFieldColumn[]): string {
  const parts: string[] = [];

  for (const col of columns) {
    const cellValue = row[col.key];
    let part = '';

    if (col.type === 'multiselect') {
      const selected = new Set(normalizeMultiValue(cellValue));
      const known = (col.options ?? []).filter((opt) => selected.has(opt.value));
      const knownValues = new Set(known.map((opt) => opt.value));
      const unknown = [...selected].filter((id) => !knownValues.has(id));
      part = [...known.map((opt) => opt.label), ...unknown].join(', ');
    } else if (col.type === 'orderedlist') {
      part = normalizeOrderedValue(cellValue)
        .filter((item) => item.enabled)
        .map((item) => optionLabel(col, item.id))
        .join(', ');
    } else if (col.type === 'select') {
      const selected = toPrimitiveString(cellValue);
      part = selected ? optionLabel(col, selected) : '';
    } else if (col.type === 'checkbox') {
      part = cellValue === true ? col.label : '';
    } else if (col.type !== 'password') {
      part = toPrimitiveString(cellValue).trim();
    }

    if (part) {
      parts.push(part);
    }
  }

  return parts.join(' · ');
}

const RowChevron = ({ expanded }: { expanded: boolean }) => (
  <svg
    className={`h-4 w-4 opacity-60 transition-transform duration-200 ${expanded ? 'rotate-90' : ''}`}
    xmlns="http://www.w3.org/2000/svg"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth={1.5}
    stroke="currentColor"
  >
    <path strokeLinecap="round" strokeLinejoin="round" d="M8.25 4.5l7.5 7.5-7.5 7.5" />
  </svg>
);

const RemoveIcon = () => (
  <svg
    className="h-4 w-4"
    xmlns="http://www.w3.org/2000/svg"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth={1.5}
    stroke="currentColor"
  >
    <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
  </svg>
);

function normalizeRows(
  rows: Record<string, unknown>[],
  columns: TableFieldColumn[],
): Record<string, unknown>[] {
  return rows.map((row) => {
    const normalized: Record<string, unknown> = Object.assign({}, row);
    for (const col of columns) {
      if (!(col.key in normalized)) {
        normalized[col.key] = defaultCellValue(col);
      }
    }
    return normalized;
  });
}

function normalizeRowDependencies(
  row: Record<string, unknown>,
  columns: TableFieldColumn[],
): Record<string, unknown> {
  const normalizedRow: Record<string, unknown> = Object.assign({}, row);

  columns.forEach((col) => {
    if (col.type === 'multiselect') {
      const filteredOptions = getFilteredSelectOptions(col, normalizedRow);
      const validValues = new Set(filteredOptions.map((opt) => opt.value));
      const currentValues = normalizeMultiValue(normalizedRow[col.key]);

      normalizedRow[col.key] = currentValues.filter((entry) => validValues.has(entry));
      return;
    }

    if (col.type !== 'select') {
      return;
    }

    const filteredOptions = getFilteredSelectOptions(col, normalizedRow);
    const currentValue = toPrimitiveString(normalizedRow[col.key]);
    const currentValueIsValid = filteredOptions.some((opt) => opt.value === currentValue);
    const nonEmptyOptions = filteredOptions.filter((opt) => opt.value !== '');

    if (nonEmptyOptions.length === 1) {
      normalizedRow[col.key] = nonEmptyOptions[0].value;
      return;
    }

    if (currentValue && !currentValueIsValid) {
      normalizedRow[col.key] = '';
    }
  });

  return normalizedRow;
}

function normalizeTableRows(
  rows: Record<string, unknown>[],
  columns: TableFieldColumn[],
): Record<string, unknown>[] {
  return normalizeRows(rows, columns).map((row) => normalizeRowDependencies(row, columns));
}

function getFilteredSelectOptions(
  column: TableFieldColumn,
  row: Record<string, unknown>,
): Array<{
  value: string;
  label: string;
  description?: string;
  childOf?: string;
}> {
  const options = (column.options ?? []).map((opt) => ({
    value: opt.value,
    label: opt.label ?? opt.value,
    description: opt.description,
    childOf: opt.childOf,
  }));

  const filterByField = column.filterByField;
  if (!filterByField) {
    return options.filter((opt) => !opt.childOf);
  }

  const rawFilterValue = row[filterByField];
  const filterValue = toOptionalPrimitiveString(rawFilterValue);

  if (!filterValue) {
    return options.filter((opt) => !opt.childOf);
  }

  return options.filter((opt) => !opt.childOf || opt.childOf === filterValue);
}

export const TableField = ({ field, value, onChange, disabled }: TableFieldProps) => {
  const isDisabled = disabled ?? false;
  const [rowIds, setRowIds] = useState(() => (value ?? []).map((_, index) => `row-${index}`));
  // Rows present on first render start collapsed; only rows the user opens or adds are listed here.
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(new Set());
  const nextRowIdRef = useRef(rowIds.length);
  const collapsible = field.collapsible ?? false;
  const valueLength = (value ?? []).length;

  const columns = useMemo(() => field.columns ?? [], [field.columns]);
  const rows = useMemo(() => normalizeTableRows(value ?? [], columns), [value, columns]);
  const rowEntries = useMemo(() => buildRowEntries(rows, rowIds), [rows, rowIds]);

  useDependencyEffect(() => {
    setRowIds((currentRowIds) => {
      if (valueLength > currentRowIds.length) {
        const newIds = Array.from(
          { length: valueLength - currentRowIds.length },
          () => `row-${nextRowIdRef.current++}`,
        );
        return [...currentRowIds, ...newIds];
      }

      if (valueLength < currentRowIds.length) {
        return currentRowIds.slice(0, valueLength);
      }

      return currentRowIds;
    });
  }, [valueLength]);

  // Use minmax(0, ...) so the grid can shrink inside the settings modal.
  // Use fixed width for delete button column to ensure header/data alignment.
  const gridTemplate = 'sm:grid-cols-(--table-cols)';

  const tableCols = useMemo(() => {
    if (columns.length === 0) {
      return 'minmax(0,1fr) 2rem';
    }

    const colDefs = columns.map((_, idx) => (idx === 0 ? 'minmax(0,180px)' : 'minmax(0,1fr)'));
    return `${collapsible ? '2rem ' : ''}${colDefs.join(' ')} 2rem`;
  }, [columns, collapsible]);
  const tableStyle: CSSProperties & { '--table-cols': string } = {
    '--table-cols': tableCols,
  };

  const commitRows = (nextRows: Record<string, unknown>[]) => {
    onChange(normalizeTableRows(nextRows, columns));
  };

  const updateCell = (rowIndex: number, key: string, cellValue: unknown) => {
    const next = rows.map((row, idx) => (idx === rowIndex ? { ...row, [key]: cellValue } : row));
    commitRows(next);
  };

  const addRow = () => {
    const newRow: Record<string, unknown> = {};
    columns.forEach((col) => {
      newRow[col.key] = defaultCellValue(col);
    });
    const newRowId = `row-${nextRowIdRef.current++}`;
    setRowIds((current) => [...current, newRowId]);
    setExpandedIds((current) => new Set(current).add(newRowId));
    commitRows([...rows, newRow]);
  };

  const toggleRow = (rowId: string) => {
    setExpandedIds((current) => {
      const next = new Set(current);
      if (!next.delete(rowId)) {
        next.add(rowId);
      }
      return next;
    });
  };

  const removeRow = (rowIndex: number) => {
    const removedId = rowIds[rowIndex];
    if (removedId !== undefined) {
      setExpandedIds((current) => {
        const next = new Set(current);
        next.delete(removedId);
        return next;
      });
    }
    const next = rows.filter((_, idx) => idx !== rowIndex);
    setRowIds((current) => current.filter((_, idx) => idx !== rowIndex));
    commitRows(next);
  };

  if (rows.length === 0) {
    return (
      <div className="space-y-3">
        {field.emptyMessage && <p className="text-sm opacity-70">{field.emptyMessage}</p>}
        <button
          type="button"
          onClick={addRow}
          disabled={isDisabled}
          className="hover-action rounded-lg border border-(--border-muted) bg-(--bg-soft) px-3 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60"
        >
          {field.addLabel || 'Add'}
        </button>
      </div>
    );
  }

  const isExpanded = (rowKey: string) => !collapsible || expandedIds.has(rowKey);

  const removeButton = (rowIndex: number) => (
    <button
      type="button"
      onClick={() => removeRow(rowIndex)}
      disabled={isDisabled}
      className="hover-action rounded-full p-1.5 disabled:cursor-not-allowed disabled:opacity-60"
      aria-label="Remove row"
    >
      <RemoveIcon />
    </button>
  );

  const chevronButton = (rowKey: string, expanded: boolean) => (
    <button
      type="button"
      onClick={() => toggleRow(rowKey)}
      aria-expanded={expanded}
      aria-label={expanded ? 'Collapse row' : 'Edit row'}
      className="hover-action rounded-full p-1.5"
    >
      <RowChevron expanded={expanded} />
    </button>
  );

  return (
    <div className="min-w-0 space-y-3" style={tableStyle}>
      {/* A collapsible row stacks its cells under their own labels, so it has no column header. */}
      {!collapsible && (
        <div
          className={`hidden sm:grid ${gridTemplate} min-w-0 items-start gap-3 text-xs font-medium opacity-70`}
        >
          {columns.map((col) => (
            <div key={col.key} className="min-w-0 truncate">
              {col.label}
            </div>
          ))}
          <div />
        </div>
      )}

      <div className="min-w-0 space-y-3">
        {rowEntries.map(({ row, key: rowKey }, rowIndex) => {
          const expanded = isExpanded(rowKey);

          if (!expanded) {
            const summary = summarizeRow(row, columns);
            return (
              <div key={rowKey} className="min-w-0 space-y-3">
                <div className="flex min-w-0 items-center gap-1">
                  {chevronButton(rowKey, false)}
                  <button
                    type="button"
                    onClick={() => toggleRow(rowKey)}
                    title={summary || undefined}
                    className="min-w-0 flex-1 truncate py-1.5 text-left text-sm"
                  >
                    {summary || <span className="opacity-60">Not set</span>}
                  </button>
                  {removeButton(rowIndex)}
                </div>
                <div className="border-t border-(--border-muted) opacity-60" />
              </div>
            );
          }

          const cells = columns.map((col) => {
            const cellValue = row[col.key];
            const usedElsewhere = col.uniqueAcrossRows
              ? valuesUsedInOtherRows(rows, rowIndex, col.key)
              : new Set<string>();

            const mobileLabel = (
              <div className={`text-xs font-medium opacity-70 ${collapsible ? '' : 'sm:hidden'}`}>
                {col.label}
              </div>
            );

            if (col.type === 'checkbox') {
              return (
                <div key={col.key} className="flex min-w-0 flex-col gap-1">
                  {mobileLabel}
                  <div className="pt-2">
                    <input
                      type="checkbox"
                      checked={Boolean(cellValue)}
                      onChange={(e) => updateCell(rowIndex, col.key, e.target.checked)}
                      disabled={isDisabled}
                      aria-label={`${col.label || col.key} row ${rowIndex + 1}`}
                      className="h-4 w-4 rounded border-gray-300 text-sky-600 focus:ring-sky-500 disabled:cursor-not-allowed disabled:opacity-60"
                    />
                  </div>
                </div>
              );
            }

            if (col.type === 'select') {
              const selectedValue = toPrimitiveString(cellValue);
              // A saved value that repeats another row stays pickable, so it can still be changed.
              const options = getFilteredSelectOptions(col, row).map((opt) => {
                const taken = usedElsewhere.has(opt.value) && opt.value !== selectedValue;
                return {
                  value: opt.value,
                  label: opt.label,
                  description: taken
                    ? (col.uniqueHint ?? 'Already used in another row')
                    : opt.description,
                  disabled: taken,
                };
              });

              return (
                <div key={col.key} className="flex min-w-0 flex-col gap-1">
                  {mobileLabel}
                  {isDisabled ? (
                    <div className="w-full cursor-not-allowed rounded-lg border border-(--border-muted) bg-(--bg-soft) px-3 py-2 text-sm opacity-60 shadow-sm">
                      {options.find((o) => o.value === toPrimitiveString(cellValue))?.label ||
                        'Select...'}
                    </div>
                  ) : (
                    <DropdownList
                      options={options}
                      value={toPrimitiveString(cellValue)}
                      onChange={(val) =>
                        updateCell(rowIndex, col.key, Array.isArray(val) ? val[0] : val)
                      }
                      placeholder={col.placeholder || 'Select...'}
                      widthClassName="w-full"
                    />
                  )}
                </div>
              );
            }

            if (col.type === 'multiselect') {
              const ownValues = new Set(normalizeMultiValue(cellValue));
              // MultiSelectField has no per-option hint, so values taken by another row are
              // left out, unless this row already holds one (older data), which stays untickable.
              const options = getFilteredSelectOptions(col, row)
                .filter((opt) => !usedElsewhere.has(opt.value) || ownValues.has(opt.value))
                .map((opt) => ({
                  value: opt.value,
                  label: opt.label,
                  description: opt.description,
                  childOf: opt.childOf,
                }));
              const selectedValues = normalizeMultiValue(cellValue).filter((entry) =>
                options.some((option) => option.value === entry),
              );
              const multiSelectField: MultiSelectFieldConfig = {
                type: 'MultiSelectField',
                key: `${field.key}_${rowIndex}_${col.key}`,
                label: col.label,
                value: selectedValues,
                options,
                variant: 'dropdown',
                placeholder: col.placeholder || 'Select...',
              };

              return (
                <div key={col.key} className="flex min-w-0 flex-col gap-1">
                  {mobileLabel}
                  <MultiSelectField
                    field={multiSelectField}
                    value={selectedValues}
                    onChange={(nextValues) => {
                      const normalizedValues = (nextValues ?? [])
                        .map((entry) => entry.trim())
                        .filter((entry) => entry.length > 0);
                      updateCell(rowIndex, col.key, normalizedValues);
                    }}
                    disabled={isDisabled}
                  />
                </div>
              );
            }

            if (col.type === 'orderedlist') {
              const orderedListField: OrderableListFieldConfig = {
                type: 'OrderableListField',
                key: `${field.key}_${rowIndex}_${col.key}`,
                label: col.label,
                value: normalizeOrderedValue(cellValue),
                options: (col.options ?? []).map((opt) => ({
                  id: opt.value,
                  label: opt.label ?? opt.value,
                  description: opt.description,
                })),
              };

              return (
                <div key={col.key} className="flex min-w-0 flex-col gap-1">
                  {mobileLabel}
                  <OrderableListField
                    field={orderedListField}
                    value={orderedListField.value}
                    onChange={(nextItems) => updateCell(rowIndex, col.key, nextItems)}
                    disabled={isDisabled}
                  />
                </div>
              );
            }

            // text/password/path
            return (
              <div key={col.key} className="flex min-w-0 flex-col gap-1">
                {mobileLabel}
                <input
                  type={col.type === 'password' ? 'password' : 'text'}
                  value={toPrimitiveString(cellValue)}
                  onChange={(e) => updateCell(rowIndex, col.key, e.target.value)}
                  placeholder={col.placeholder}
                  aria-label={`${col.label || col.key} row ${rowIndex + 1}`}
                  disabled={isDisabled}
                  className="w-full rounded-lg border border-(--border-muted) bg-(--bg-soft) px-3 py-2 text-sm transition-colors focus:border-sky-500 focus:ring-2 focus:ring-sky-500/50 focus:outline-hidden disabled:cursor-not-allowed disabled:opacity-60"
                />
              </div>
            );
          });

          if (collapsible) {
            // Chevron and remove button share the top line; the cells line up with the summary text.
            return (
              <div
                key={rowKey}
                className="grid min-w-0 grid-cols-[2rem_minmax(0,1fr)_2rem] items-start gap-x-1 gap-y-3"
                style={{ overflow: 'visible' }}
              >
                <div className="flex items-start pt-1.5">{chevronButton(rowKey, true)}</div>
                <div className="flex min-w-0 flex-col gap-4">{cells}</div>
                <div className="flex items-start pt-1.5">{removeButton(rowIndex)}</div>
                <div className="col-span-full border-t border-(--border-muted) opacity-60" />
              </div>
            );
          }

          return (
            <div
              key={rowKey}
              className={`grid grid-cols-1 ${gridTemplate} min-w-0 items-start gap-3`}
              style={{ overflow: 'visible' }}
            >
              {cells}

              <div className="flex items-start pt-1.5">{removeButton(rowIndex)}</div>

              <div className="col-span-full border-t border-(--border-muted) opacity-60" />
            </div>
          );
        })}
      </div>

      <button
        type="button"
        onClick={addRow}
        disabled={isDisabled}
        className="hover-action rounded-lg border border-(--border-muted) bg-(--bg-soft) px-3 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60"
      >
        {field.addLabel || 'Add'}
      </button>
    </div>
  );
};
