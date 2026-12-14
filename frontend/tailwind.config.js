/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./src/**/*.{html,ts}",
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Plus Jakarta Sans"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      colors: {
        // Anchored directly on sampled #50615f (Nordic Pine-Slate)
        pine: {
          950: '#2b3635',
          900: '#354241',
          850: '#42514f',
          800: '#50615f',
          700: '#627573',
          600: '#768a87',
        },
        seafoam: {
          900: '#273d3a',
          700: '#4d7d74',
          600: '#5d9187',
          500: '#6ea399',
          300: '#bfe0d9',
        },
        clay: {
          900: '#42302c',
          700: '#7d564c',
          600: '#94675b',
          500: '#a8786b',
          300: '#e5c2b8',
        },
        sand: {
          900: '#3f392a',
          700: '#8a7a53',
          600: '#a69364',
          500: '#b8a474',
          300: '#e6d9b5',
        },
        mist: {
          100: '#f1f4f3',
          200: '#d8e0de',
          300: '#b5c2bf',
          400: '#93a4a0',
        },
      }
    },
  },
  plugins: [],
}
