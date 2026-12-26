"""CFF glyphs checked in the printed PDF against the exact WinAnsi slot.

Each value is the stored byte, the printed character and SHA-256 of the
recorded glyph outline. Matching only font names can corrupt true numbers:
the slot named "six" here can be either a multiplication or a plus-minus.
"""

SYMBOLS = {
    "AdvP3D3256": {
        "six": ("36", "±", "38c78a4f25190f269020ccd137ce26a9e42267c55eef1ab0d09aeb708db13141"),
    },
    "AdvP3EAA99": {
        "D": ("44", "Δ", "4a9644dc0308add5d0a1e67eccc432a48b9d9f713570e7b9652017c3172eac65"),
        "H": ("48", "Θ", "5f7dca4d7fb8fdaf08a42458db346b859de4c5373a81568010341834cd9ff4d9"),
        "V": ("56", "Ω", "9f1312c3e5b7420ce0b7c11ba13d706e17fa9b4f6a3eb26a6a57e69bae0c4d7c"),
        "b": ("62", "β", "3dc2e9a7ca5d8aaf9902157f763ae40065b4be5befaa518200cf130fe6f070d2"),
        "e": ("65", "ε", "b4f862ceda0d4ec7f9b196e4874941c61a514280807a97457d3440162bb0c360"),
        "g": ("67", "η", "3991750971ad0216a146d997a89dd85db3940eaf67af17c2cfb9380d7198dbc5"),
        "s": ("73", "σ", "5a77274fcf44ea2f6a664d5a195dd959950fc3a05442b2391fff73e9250574e0"),
        "t": ("74", "τ", "9d886deaa38ad63186e608a2374c702cfc1aeef20c9ec2840bb7a2e2c2a6fad1"),
        "x": ("78", "χ", "73843b8bda123cef2d028ab10b3a5c54d40fd6e8ff8948345e827b7fe0814957"),
    },
    "AdvP43A417": {
        "D": ("44", "Δ", "9a64b6a02f7bfdb1af5f1c0700e97824ed37c55dd351bced2425529de94d9925"),
        "s": ("73", "σ", "c5f86cb723594fdcf8a4c24b458d754364df6cfde549e3c73758176e63ee2464"),
        "t": ("74", "τ", "6a4ae0081ee5d0557975c7c814d8474081f35e92d7600c8cf9e6c04cfb3583e3"),
        "x": ("78", "χ", "6bd14fab28d09e29360f83587169af6425c13e7bd33446316116c795ed66f20b"),
    },
    "AdvP43B38B": {
        "V": ("56", "Ω", "46abb12a16766d5acc96201436798c3a3d08eff6b1946c399586912cf65f379a"),
        "a": ("61", "α", "a3f524a5a39430289ca95c742949aa9c2cd5abbcbfaa48ce0fd91e40a3d01102"),
        "b": ("62", "β", "a1c2a3f6e279854eac1a75602ec10e45e5fb9ce84295cd49a2fa9f3c562b5c14"),
        "c": ("63", "γ", "693a76be5cfb95cb6640417835f5506bc5420477bcf9e8b85013bb2f7856575e"),
        "e": ("65", "ε", "c939f6aaa191c34bb4bd310a7c8c3280e63c136c44bcc346f244c46be55288d9"),
        "g": ("67", "η", "7ec8f9951bc988e6266a5c6f2c52d4a71214a99ea4d35c42d6b05acd423f2632"),
        "h": ("68", "θ", "980c04a934230af08bd2e3fbb2288bee5c7b59aa3dda8dce1d2eb32f924d7d99"),
        "l": ("6c", "λ", "ab4e03fa28c00b7718626d7ab75e71cef7d41e9ac7eecd4dacfd349b4fb8af75"),
        "m": ("6d", "μ", "46f85cf114213438902cc7b78b3bc2a7b24e146984613e17e04c3f7fba7fa0d4"),
        "p": ("70", "π", "f3736686d43ab6e54313fe30db66e3dea43aeda4795f8ece013bc9b79dff3b4b"),
        "r": ("72", "ρ", "ee497b31aec7176f95989bfce75438510e371e33ad36d518d00516cb37ac7a02"),
        "s": ("73", "σ", "a62a256531973d7afd77a3ed9b8aba23a495f2263bc390438e327360e47b8463"),
        "t": ("74", "τ", "099e0d1b5915d5a58cffc58efce22d97bb0f51bbc150a2fbf51069541653d330"),
        "x": ("78", "χ", "be5caa4b910de6d00bd0730d38fd96ed9ea5a307d36733d1103073007361f84c"),
    },
    "AdvP44E6F4": {
        "u": ("75", "°", "adfdb264b18c2f84287171aa05eab0b5bc51444d75eda9a28eac2ead5e8f091a"),
    },
    "AdvPi1": {
        "ampersand": ("26", "≈", "84605f6d518c262e45d6993d751456f11924dc4e3b17e843baef9548cd0d5567"),
        "asciicircum": ("5e", "≃", "8a6fc1369bd8491c326d5aeba8fa113fe9bb6af1e1311e4551e88b4303380696"),
        "asterisk": ("2a", "∼", "5af6855aa60c5d286ccab2ffc9de2a81ccda5eda9b7724ec900d2d74135e7958"),
        "exclam": ("21", "∝", "84724a88f5717b592403ef7a06f860d7fb94083f63181b04f15a089b9e97f498"),
        "period": ("2e", "•", "8b211b0ee70531e0d1b960bcd1a898fb7118641d8b427f9508e6c23f055ba019"),
        "plus": ("2b", "±", "633d542690b3f87fb9d0cb4204e1825e8df13ef77c22e586480e38f3a0178067"),
        "question": ("3f", "→", "fba7a8545e6e3388200ed87f565586f059ac61538d37c0ceb788f486b86e77fc"),
        "six": ("36", "×", "2d7f9942f7aadff3f4269250586f6808d8fe88c967ad06d580727a54a1da56d9"),
    },
}
