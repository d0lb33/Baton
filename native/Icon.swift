import AppKit

let path = URL(fileURLWithPath:CommandLine.arguments[1])
for scale in [1,2] {
    for edge in [16,32,128,256,512] {
        let pixels = edge * scale
        let rep = NSBitmapImageRep(bitmapDataPlanes:nil,pixelsWide:pixels,pixelsHigh:pixels,bitsPerSample:8,
            samplesPerPixel:4,hasAlpha:true,isPlanar:false,colorSpaceName:.deviceRGB,bytesPerRow:0,bitsPerPixel:0)!
        let ctx = NSGraphicsContext(bitmapImageRep:rep)!
        NSGraphicsContext.current = ctx
        ctx.cgContext.scaleBy(x:CGFloat(pixels)/1024,y:CGFloat(pixels)/1024)
        let box = NSBezierPath(roundedRect:NSRect(x:78,y:78,width:868,height:868),xRadius:202,yRadius:202)
        let gradient = NSGradient(colors:[NSColor(srgbRed:0.18,green:0.82,blue:0.87,alpha:1),
                                          NSColor(srgbRed:0.015,green:0.48,blue:0.51,alpha:1),
                                          NSColor(srgbRed:0.02,green:0.19,blue:0.28,alpha:1)])!
        gradient.draw(in:box,angle:-50)
        NSColor.white.setFill()
        let envelope = NSBezierPath(roundedRect:NSRect(x:217,y:307,width:590,height:410),xRadius:58,yRadius:58)
        envelope.fill()
        envelope.addClip()
        let flap = NSBezierPath()
        flap.move(to:NSPoint(x:192,y:703)); flap.line(to:NSPoint(x:472,y:483))
        flap.curve(to:NSPoint(x:552,y:483), controlPoint1:NSPoint(x:501,y:460), controlPoint2:NSPoint(x:523,y:460))
        flap.line(to:NSPoint(x:832,y:703))
        flap.move(to:NSPoint(x:209,y:308)); flap.line(to:NSPoint(x:413,y:527))
        flap.move(to:NSPoint(x:815,y:308)); flap.line(to:NSPoint(x:611,y:527))
        NSColor(srgbRed:0.02,green:0.48,blue:0.53,alpha:1).setStroke()
        flap.lineWidth = 30; flap.stroke()
        NSGraphicsContext.current = nil
        let file = "icon_\(edge)x\(edge)" + (scale == 2 ? "@2x":"") + ".png"
        try rep.representation(using:.png,properties:[:])!.write(to:path.appendingPathComponent(file))
    }
}
