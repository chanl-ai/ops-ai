'use client';

import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar';
import { Card, CardContent } from '@/components/ui/card';
import { useBrand } from '@/hooks/queries';
import { initials } from '@/lib/format';
import { cn } from '@/lib/utils';

/**
 * The card every sign-in screen sits in: the form on the left, the install's panel on the right on wide screens.
 */
export function AuthFormWrapper({ children, className, showPanel = true }: { children: React.ReactNode; className?: string; showPanel?: boolean }) {
  const brand = useBrand();
  return (
    <div className={cn('flex flex-col gap-6', className)}>
      <Card className="overflow-hidden p-0">
        <CardContent className={cn('grid p-0', showPanel && 'md:grid-cols-2')}>
          <div className="p-6 md:p-8">{children}</div>
          {showPanel && (
            <div className="relative hidden bg-gradient-to-br from-primary/90 to-primary/70 md:block dark:from-primary/80 dark:to-primary/50">
              <div className="relative flex h-full flex-col justify-between p-8 text-primary-foreground">
                <div className="flex items-center gap-2">
                  <BrandMark className="bg-white/20 text-white" />
                  {brand.name && <span className="text-lg font-semibold">{brand.name}</span>}
                </div>
                <div className="flex flex-col gap-2">
                  <h2 className="text-2xl font-semibold">Ops AI</h2>
                  <p className="text-sm text-primary-foreground/80">Agents, workflows and the people who review them, in one console.</p>
                </div>
                <p className="text-xs text-primary-foreground/60">Signed-in activity is recorded in the audit log.</p>
              </div>
            </div>
          )}
        </CardContent>
      </Card>
      <p className="text-center text-xs text-balance text-muted-foreground">{brand.name && `For ${brand.name} staff. `}Need access? Ask your workspace admin.</p>
    </div>
  );
}

/** The install's logo, or the initials of its name, or of Ops AI when it has none. */
export function BrandMark({ className }: { className?: string }) {
  const brand = useBrand();
  return (
    <Avatar className="size-8 rounded-lg">
      {brand.logo && <AvatarImage src={brand.logo} alt="" className="object-cover" />}
      <AvatarFallback className={cn('rounded-lg bg-primary text-sm font-semibold text-primary-foreground', className)}>{initials(brand.name ?? 'Ops AI')}</AvatarFallback>
    </Avatar>
  );
}

/** Heading block shared by the forms. */
export function AuthHeading({ title, description, icon }: { title: string; description?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-1 text-center">
      {icon && <div className="mb-3 flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">{icon}</div>}
      <h1 className="text-2xl font-semibold">{title}</h1>
      {description && <p className="text-balance text-muted-foreground">{description}</p>}
    </div>
  );
}

export function AuthError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p className="rounded-md border border-destructive/20 bg-destructive/10 p-3 text-center text-sm text-destructive-text" role="alert" data-testid="auth-error">
      {message}
    </p>
  );
}
