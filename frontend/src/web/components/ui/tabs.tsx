import * as TabsPrimitive from '@radix-ui/react-tabs'
import * as React from 'react'
import { cn } from '@/lib/utils'
import { Mark, Marks } from '@/web/motion/Mark'

/** The current tab, which Radix keeps to itself. */
const CurrentTab = React.createContext<string | null>(null)

export function Tabs({
  value,
  ...props
}: React.ComponentProps<typeof TabsPrimitive.Root> & { value: string }) {
  return (
    <CurrentTab value={value}>
      <TabsPrimitive.Root value={value} {...props} />
    </CurrentTab>
  )
}

/** A tab strip whose mark glides between tabs. */
export function TabsList({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.List>) {
  return (
    <Marks>
      <TabsPrimitive.List
        className={cn(
          'inline-flex items-center gap-0.5 rounded-control border border-border bg-surface-inset p-0.5 shadow-inset',
          className,
        )}
        {...props}
      />
    </Marks>
  )
}

export function TabsTrigger({
  className,
  children,
  ...props
}: React.ComponentProps<typeof TabsPrimitive.Trigger>) {
  return (
    <TabsPrimitive.Trigger
      className={cn(
        'target relative inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-1 text-ui font-medium text-text-muted',
        'transition-colors duration-[var(--duration-fast)] hover:text-text data-[state=active]:text-text',
        'disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4',
        className,
      )}
      {...props}
    >
      {React.use(CurrentTab) === props.value ? <Mark radius={6} /> : null}
      {children}
    </TabsPrimitive.Trigger>
  )
}

export const TabsContent = TabsPrimitive.Content
