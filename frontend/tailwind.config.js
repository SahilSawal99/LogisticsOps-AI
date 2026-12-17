/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        // Headings and the wordmark only.
        display: ['Archivo', 'ui-sans-serif', 'system-ui', 'Helvetica Neue', 'sans-serif'],
        // Everything else, including every complaint body on the page.
        sans: ['"Public Sans"', 'ui-sans-serif', 'system-ui', 'Helvetica Neue', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },

      // A real scale, with line-height and tracking bound to each step, so a
      // size cannot be picked without the leading that goes with it. Before
      // this, 91 of 98 type sizes in the app were text-xs or text-sm: one
      // undifferentiated 12-14px wall with no hierarchy to scan by.
      fontSize: {
        // Small meta labels. Uppercase belongs HERE and nowhere else.
        micro: ['0.6875rem', { lineHeight: '1rem', letterSpacing: '0.06em' }],
        label: ['0.75rem', { lineHeight: '1.1rem', letterSpacing: '0.04em' }],
        // Dense table and chip text.
        meta: ['0.8125rem', { lineHeight: '1.25rem' }],
        // Body: complaint text, drafted replies, anything actually read.
        body: ['0.9375rem', { lineHeight: '1.6' }],
        // Headings.
        h3: ['1rem', { lineHeight: '1.4', letterSpacing: '-0.005em' }],
        h2: ['1.25rem', { lineHeight: '1.3', letterSpacing: '-0.01em' }],
        h1: ['1.75rem', { lineHeight: '1.15', letterSpacing: '-0.02em' }],
        // Figures on the dashboard tiles.
        figure: ['2.25rem', { lineHeight: '1.05', letterSpacing: '-0.03em' }],
      },

      colors: {
        // A near-black with a trace of warmth, so it sits with the paper
        // background instead of punching a cold hole in it. Pure #000 against
        // a warm ground reads as harsh at this border weight.
        ink: {
          DEFAULT: '#1a1a18',
          soft: '#55554e',   // 7.3:1 on paper: secondary, still readable
        },
        paper: {
          DEFAULT: '#fdfcf7',
          sunk: '#f4f2e9',
        },
        agent: {
          bg: '#0f1115',
          surface: '#171a1f',
          card: '#1e222a',
          border: '#2d333b',
          accent: '#58a6ff',
          success: '#3fb950',
          warning: '#d29922',
          danger: '#f85149',
          muted: '#8b949e'
        }
      },
      animation: {
        'pulse-slow': 'pulse 2s cubic-bezier(0.4, 0, 0.6, 1) infinite',
        'stream-in': 'streamIn 0.3s ease-out forwards'
      },
      keyframes: {
        streamIn: {
          '0%': { opacity: '0', transform: 'translateY(8px)' },
          '100%': { opacity: '1', transform: 'translateY(0)' }
        }
      }
    }
  },
  plugins: []
}