// The JSX runtime of the interface (see the Vite configs): React's own, with the texts put through the dictionary.
import * as React from 'react/jsx-runtime'
import { translated } from './translate'

export const Fragment = React.Fragment
export const jsx: typeof React.jsx = (type, props, key) => React.jsx(type, translated(type, props), key)
export const jsxs: typeof React.jsxs = (type, props, key) => React.jsxs(type, translated(type, props), key)
