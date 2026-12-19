'use client';

import { TextCell } from '@/components/shared/table-cells';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';

/**
 * A fixed grid of text cells under a header, for a file's own rows (a CSV): the columns are whatever the file holds, so
 * they cannot be declared as data-table columns, and the rows are already cut to the cap, so there is nothing to page,
 * sort or filter. A cell cut to its column opens whole in a popover (`TextCell`).
 */
export function DataTableGrid({ header, rows }: { header: string[]; rows: string[][] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          {header.map((h, i) => (
            <TableHead key={i}>{h}</TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row, r) => (
          <TableRow key={r}>
            {header.map((_, c) => (
              <TableCell key={c}>
                <TextCell>{row[c] ?? ''}</TextCell>
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
