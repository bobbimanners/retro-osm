"""RetroMap 5x7 glyphs; same alphabet as Apple II renderer."""
FONT=[[14, 17, 17, 31, 17, 17, 17], [30, 17, 17, 30, 17, 17, 30], [14, 17, 16, 16, 16, 17, 14], [30, 17, 17, 17, 17, 17, 30], [31, 16, 16, 30, 16, 16, 31], [31, 16, 16, 30, 16, 16, 16], [14, 17, 16, 23, 17, 17, 14], [17, 17, 17, 31, 17, 17, 17], [14, 4, 4, 4, 4, 4, 14], [7, 2, 2, 2, 2, 18, 12], [17, 18, 20, 24, 20, 18, 17], [16, 16, 16, 16, 16, 16, 31], [17, 27, 21, 21, 17, 17, 17], [17, 25, 21, 19, 17, 17, 17], [14, 17, 17, 17, 17, 17, 14], [30, 17, 17, 30, 16, 16, 16], [14, 17, 17, 17, 21, 18, 13], [30, 17, 17, 30, 20, 18, 17], [15, 16, 16, 14, 1, 1, 30], [31, 4, 4, 4, 4, 4, 4], [17, 17, 17, 17, 17, 17, 14], [17, 17, 17, 17, 17, 10, 4], [17, 17, 17, 21, 21, 27, 17], [17, 17, 10, 4, 10, 17, 17], [17, 17, 10, 4, 4, 4, 4], [31, 1, 2, 4, 8, 16, 31], [14, 17, 19, 21, 25, 17, 14], [4, 12, 4, 4, 4, 4, 14], [14, 17, 1, 2, 4, 8, 31], [30, 1, 1, 14, 1, 1, 30], [2, 6, 10, 18, 31, 2, 2], [31, 16, 16, 30, 1, 1, 30], [14, 16, 16, 30, 17, 17, 14], [31, 1, 2, 4, 8, 8, 8], [14, 17, 17, 14, 17, 17, 14], [14, 17, 17, 15, 1, 1, 14]]

import math
def raster(raw, theta):
    # Physical pixels are 2 DHGR dots wide. Rotate in square coordinates,
    # then sample on the actual DHGR lattice. Add a one-dot margin.
    sw,sh=len(raw)*6,7
    c,s=math.cos(theta),math.sin(theta)
    w=2*math.ceil(abs(c)*sw+abs(s)*sh)
    h=math.ceil(abs(s)*sw+abs(c)*sh)
    def glyph(ch, row):
        if 65<=ch<=90: return FONT[ch-65][row]
        if 48<=ch<=57: return FONT[ch-48+26][row]
        if ch==45: return 14 if row==3 else 0
        if ch==46: return 4 if row==6 else 0
        if ch==32: return 0
        return [14,17,2,4,4,0,4][row]
    stride=(w+7)//8
    bits=bytearray(stride*h)
    for y in range(h):
        for x in range(w):
            u=(x+0.5-w/2)/2
            v=y+0.5-h/2
            sx=math.floor(c*u+s*v+sw/2)
            sy=math.floor(-s*u+c*v+sh/2)
            if 0<=sx<sw and 0<=sy<sh:
                i,col=divmod(sx,6)
                if col<5 and glyph(raw[i],sy)&(16>>col):
                    bits[y*stride+x//8]|=128>>(x%8)
    return w,h,bytes(bits)
