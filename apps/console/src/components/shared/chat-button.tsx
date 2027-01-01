import * as React from 'react';

import { LoadingButton, type LoadingButtonProps } from '@/components/shared/loading-button';
import { Button, buttonVariants } from '@/components/ui/button';
import { cn } from '@/lib/utils';

const SMALL = 'h-7 gap-1 px-2.5 text-xs has-[>svg]:px-2 [&_svg]:size-3.5';

/** What stands beside the reply's words, as its icons and its lines of what was done: muted until pointed at or focused. */
export const chatQuiet = 'text-muted-foreground hover:text-foreground focus-visible:text-foreground';

/** The look of a chat button, for the part of a pressable card that says what the press does. */
export const chatButtonLook = cn(buttonVariants({ variant: 'outline', size: 'sm' }), SMALL);

/**
 * The one button size of the chat: in replies, on their cards and under the message box. Smaller than the console's own,
 * so the reply's words stay the largest thing in the list. `isLoading` works as on LoadingButton.
 */
export function ChatButton({ isLoading, loadingText, showSpinner, className, ...props }: Omit<LoadingButtonProps, 'size'>) {
  const look = cn(SMALL, className);
  return isLoading === undefined ? <Button size="sm" className={look} {...props} /> : <LoadingButton size="sm" className={look} isLoading={isLoading} loadingText={loadingText} showSpinner={showSpinner} {...props} />;
}
