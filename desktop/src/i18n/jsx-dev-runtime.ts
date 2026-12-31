import * as React from 'react/jsx-dev-runtime'
import { translated } from './translate'

type Dev = (type: unknown, props: unknown, ...rest: unknown[]) => unknown
const dev = (React as unknown as { jsxDEV: Dev }).jsxDEV

export const Fragment = (React as unknown as { Fragment: unknown }).Fragment
export const jsxDEV: Dev = (type, props, ...rest) => dev(type, translated(type, props as Record<string, unknown>), ...rest)
