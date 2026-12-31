import * as React from 'react';

import * as Ui from '@/components/ui/card';
import { cn } from '@/lib/utils';

// The one frame every chat widget draws in: 14px for words, 12px for notes, a ruled header and footer. Same names as
// the base card, so a widget only changes its import. Inside a layout, which has a frame of its own, it draws without
// one (`data-widget-body`).

export const FRAME = 'gap-0 rounded-lg border-border shadow-none in-data-widget-body:rounded-none in-data-widget-body:border-0 in-data-widget-body:bg-transparent';
export const HEADER = 'gap-0.5 border-b px-3 py-2 [.border-b]:pb-2 in-data-widget-body:border-b-0 in-data-widget-body:px-0 in-data-widget-body:py-0';
export const TITLE = 'text-sm leading-5 font-medium';
export const NOTE = 'text-xs';
export const BODY = 'px-3 py-2.5 in-data-widget-body:px-0 in-data-widget-body:py-1.5';
export const FOOTER = 'border-t px-3 py-2 [.border-t]:pt-2 in-data-widget-body:border-t-0 in-data-widget-body:px-0';
/** A label beside its value, and rows of a table. */
export const FACTS = 'grid grid-cols-[minmax(0,9rem)_1fr] gap-x-4 gap-y-1 text-sm [&_dt]:text-xs [&_dt]:leading-5 [&_dt]:text-muted-foreground';
export const ROWS = 'text-xs [&_td]:px-2 [&_td]:py-1.5 [&_th]:h-8 [&_th]:px-2 [&_th]:text-xs';

type Props = React.ComponentProps<'div'>;

export const Card = ({ className, ...props }: Props) => <Ui.Card className={cn(FRAME, className)} {...props} />;
export const CardHeader = ({ className, ...props }: Props) => <Ui.CardHeader className={cn(HEADER, className)} {...props} />;
export const CardTitle = ({ className, ...props }: Props) => <Ui.CardTitle className={cn(TITLE, className)} {...props} />;
export const CardDescription = ({ className, ...props }: Props) => <Ui.CardDescription className={cn(NOTE, className)} {...props} />;
export const CardContent = ({ className, ...props }: Props) => <Ui.CardContent className={cn(BODY, className)} {...props} />;
export const CardFooter = ({ className, ...props }: Props) => <Ui.CardFooter className={cn(FOOTER, className)} {...props} />;
export const CardAction = Ui.CardAction;
