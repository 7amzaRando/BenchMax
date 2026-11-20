/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        display: ['Space Grotesk', 'Inter', 'sans-serif'],
        mono: ['JetBrains Mono', 'ui-monospace', 'monospace'],
      },
      colors: {
        border: 'color-mix(in srgb, var(--border-color) calc(<alpha-value> * 100%), transparent)',
        input: 'color-mix(in srgb, var(--border-color) calc(<alpha-value> * 100%), transparent)',
        ring: 'color-mix(in srgb, var(--primary) calc(<alpha-value> * 100%), transparent)',
        background: 'color-mix(in srgb, var(--background) calc(<alpha-value> * 100%), transparent)',
        foreground: 'color-mix(in srgb, var(--foreground) calc(<alpha-value> * 100%), transparent)',
        primary: {
          DEFAULT: 'color-mix(in srgb, var(--primary) calc(<alpha-value> * 100%), transparent)',
          light: 'color-mix(in srgb, var(--primary-light) calc(<alpha-value> * 100%), transparent)',
          foreground: '#ffffff',
        },
        secondary: {
          DEFAULT: 'color-mix(in srgb, var(--secondary) calc(<alpha-value> * 100%), transparent)',
          foreground: '#ffffff',
        },
        destructive: {
          DEFAULT: 'color-mix(in srgb, var(--danger) calc(<alpha-value> * 100%), transparent)',
          foreground: '#ffffff',
        },
        muted: {
          DEFAULT: 'color-mix(in srgb, var(--muted-bg) calc(<alpha-value> * 100%), transparent)',
          foreground: 'color-mix(in srgb, var(--muted-fg) calc(<alpha-value> * 100%), transparent)',
        },
        card: {
          DEFAULT: 'color-mix(in srgb, var(--card-bg) calc(<alpha-value> * 100%), transparent)',
          foreground: 'var(--foreground)',
        },
      },
      borderRadius: {
        lg: '0.75rem',
        md: '0.5rem',
        sm: '0.375rem',
      },
      boxShadow: {
        soft: '0 1px 3px 0 rgb(0 0 0 / 0.05), 0 1px 2px -1px rgb(0 0 0 / 0.05)',
        card: '0 4px 16px -4px rgb(0 0 0 / 0.08), 0 2px 8px -2px rgb(0 0 0 / 0.06)',
        elevated: '0 12px 32px -8px rgb(0 0 0 / 0.12), 0 4px 16px -4px rgb(0 0 0 / 0.08)',
      },
    },
  },
  plugins: [],
}
