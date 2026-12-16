<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="512" height="512">
  <title>RomPrepper</title>
  <defs>
    <linearGradient id="shell" x2="0" y2="1">
      <stop stop-color="{{ icon_paper }}"/>
      <stop offset="1" stop-color="{{ icon_ink }}"/>
    </linearGradient>
    <linearGradient id="letters" x2="0" y2="1">
      <stop stop-color="{{ icon_main_end }}"/>
      <stop offset=".5" stop-color="{{ icon_main }}"/>
      <stop offset=".51" stop-color="{{ icon_mark }}"/>
      <stop offset="1" stop-color="{{ icon_mark }}"/>
    </linearGradient>
  </defs>
  <g stroke="#11111b" stroke-width="4" stroke-linejoin="round">
    <path fill="url(#shell)" d="M15 58h6v-5h19v-6h10v-6h156v6h10v6h19v5h6v147h-6v8H21v-8h-6Z"/>
    <path stroke="{{ icon_shadow }}" d="M16 80h224M16 109h224M16 137h224M16 165h224"/>
    <path fill="url(#shell)" d="M49 44h158v141h12v6h5v26H32v-26h5v-6h12Z"/>
    <path fill="#222230" d="M61 62h5v-5h124v5h5v91h-5v5H66v-5h-5Z"/>
    <path fill="#363649" d="M53 217v-16h5v-6h140v6h5v16Z"/>
    <path stroke="{{ icon_orange }}" stroke-dasharray="6 3" d="M59 204h138"/>
  </g>
  <path fill="{{ icon_body }}" d="M116 173h24l-12 13Z"/>
  <path fill="{{ icon_main }}" d="M63 113 189 60v28L67 155h-4Z"/>
  <path fill="{{ icon_mark }}" d="M63 133 193 72v14L67 155h-4Z"/>
  <path fill="url(#letters)" stroke="#101019" stroke-width="3" fill-rule="evenodd"
        d="M68 139 87 84h37l8 7-5 16-13 8 10 24h-21l-7-20h-3l-7 20Zm33-43-3 8h14l3-8Zm21 43 19-55h35l9 8-6 18-12 9h-20l-7 20Zm33-43-3 8h13l3-8Z"/>
</svg>
