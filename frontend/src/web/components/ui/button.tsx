import { Slot } from '@radix-ui/react-slot'
import { cva, type VariantProps } from 'class-variance-authority'
import * as React from 'react'
import { cn } from '@/lib/utils'

// One flat family: pills, and circles for a lone icon. No outline, shadow or
// gradient: the fill tells the variants apart (base.css, `.btn-soft` and beside
// it). One primary per view. `danger` acts, `danger-soft` asks. `press` gives
// every variant the pressed shrink, `btn` the border of forced colours.
export const buttonVariants = cva(
  [
    'btn press target inline-flex shrink-0 items-center justify-center gap-2 rounded-full font-medium whitespace-nowrap',
    'select-none',
    'disabled:pointer-events-none disabled:opacity-50 aria-disabled:opacity-50',
    '[&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0',
  ].join(' '),
  {
    variants: {
      variant: {
        primary: 'bg-accent text-accent-fg hover:bg-accent-hover active:bg-accent-hover',
        secondary: 'btn-soft',
        outline: 'btn-soft',
        ghost: 'btn-ghost text-text',
        danger:
          'bg-danger text-danger-fg hover:bg-[color-mix(in_oklab,var(--danger),black_8%)] active:bg-[color-mix(in_oklab,var(--danger),black_8%)]',
        'danger-soft': 'btn-danger-soft',
        link: 'text-accent underline-offset-4 hover:underline',
      },
      size: {
        sm: 'h-7 gap-1.5 px-3 text-[0.8125rem] [&_svg]:size-3.5',
        md: 'h-9 px-4 text-ui',
        lg: 'h-11 px-6 text-ui',
        icon: 'size-9 text-ui touch:size-11',
        'icon-sm': 'size-7 text-ui touch:size-11',
      },
    },
    defaultVariants: { variant: 'secondary', size: 'md' },
  },
)

export interface ButtonProps
  extends React.ComponentProps<'button'>, VariantProps<typeof buttonVariants> {
  asChild?: boolean
}

export function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : 'button'
  return (
    <Comp
      data-slot="button"
      type={asChild ? undefined : (props.type ?? 'button')}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  )
}
