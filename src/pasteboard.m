// Small AppKit adapter. The transport handles staging and size limits.
#import <AppKit/AppKit.h>
#import <Foundation/Foundation.h>

static const NSUInteger maxPNG = 64 * 1024 * 1024;
static const NSUInteger maxText = 4 * 1024 * 1024;
static const NSUInteger maxList = 4 * 1024 * 1024;

static int fail(const char *message) {
    fprintf(stderr, "clipboard: %s\n", message);
    return 1;
}

static int emit(NSPasteboard *pb, NSInteger version, const char *kind, NSData *data) {
    if (pb.changeCount != version) {
        return fail("The clipboard changed. Try again.");
    }
    if (!data) return fail("Could not read clipboard data.");
    printf("%s\n", kind);
    if (fwrite(data.bytes, 1, data.length, stdout) != data.length) return 1;
    return fflush(stdout) != 0;
}

static int readClipboard(NSPasteboard *pb) {
    NSInteger version = pb.changeCount;
    NSMutableArray *paths = [NSMutableArray array];
    for (NSPasteboardItem *item in pb.pasteboardItems) {
        if (![item.types containsObject:NSPasteboardTypeFileURL]) continue;
        NSString *raw = [item stringForType:NSPasteboardTypeFileURL];
        NSURL *url = raw ? [NSURL URLWithString:raw] : nil;
        if (!url.isFileURL || !url.path.isAbsolutePath ||
            (url.host.length && ![url.host.lowercaseString isEqualToString:@"localhost"])) {
            return fail("Expected a local file URL.");
        }
        [paths addObject:url.path];
    }
    if (paths.count) {
        NSData *list = [NSJSONSerialization dataWithJSONObject:paths options:0 error:NULL];
        if (list.length > maxList) return fail("Too many file names.");
        return emit(pb, version, "files", list);
    }

    NSData *png = [pb dataForType:NSPasteboardTypePNG];
    if (!png && [pb.types containsObject:NSPasteboardTypeTIFF]) {
        NSData *tiff = [pb dataForType:NSPasteboardTypeTIFF];
        if (tiff.length > 256 * 1024 * 1024) return fail("The image is too large.");
        NSBitmapImageRep *rep = tiff ? [NSBitmapImageRep imageRepWithData:tiff] : nil;
        png = [rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        if (!png) return fail("Could not convert the clipboard image to PNG.");
    }
    if (png) {
        if (png.length > maxPNG) return fail("Image exceeds 64 MiB.");
        return emit(pb, version, "png", png);
    }

    NSString *text = [pb stringForType:NSPasteboardTypeString];
    if (text) {
        NSData *bytes = [text dataUsingEncoding:NSUTF8StringEncoding];
        if (bytes.length > maxText) return fail("Text exceeds 4 MiB.");
        return emit(pb, version, "text", bytes);
    }
    return fail("Copy files, a screenshot, or text on your Mac first.");
}

static int writeClipboard(NSPasteboard *pb, NSString *kind) {
    NSUInteger limit = [kind isEqual:@"png"] ? maxPNG : maxText;
    NSFileHandle *input = NSFileHandle.fileHandleWithStandardInput;
    NSMutableData *data = [NSMutableData data];
    while (true) {
        NSData *part = [input readDataOfLength:65536];
        if (!part.length) break;
        if (data.length + part.length > limit) return fail("Clipboard input too large.");
        [data appendData:part];
    }
    NSMutableArray *objects = [NSMutableArray array];
    if ([kind isEqual:@"files"]) {
        id list = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
        if (![list isKindOfClass:NSArray.class] || ![list count]) return fail("Invalid file list.");
        for (id path in list) {
            if (![path isKindOfClass:NSString.class] || ![path isAbsolutePath] ||
                ![NSFileManager.defaultManager fileExistsAtPath:path]) {
                return fail("Could not find a received file.");
            }
            [objects addObject:[NSURL fileURLWithPath:path]];
        }
    } else if ([kind isEqual:@"png"]) {
        if (![[NSImage alloc] initWithData:data]) return fail("Could not open the image.");
        NSPasteboardItem *image = [NSPasteboardItem new];
        if (![image setData:data forType:NSPasteboardTypePNG]) return fail("Invalid PNG.");
        [objects addObject:image];
    } else if ([kind isEqual:@"text"]) {
        NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
        if (!text) return fail("Invalid UTF-8 text.");
        [objects addObject:text];
    } else {
        return fail("Unsupported clipboard operation.");
    }

    // Validate all objects before changing the previous clipboard.
    [pb clearContents];
    if (![pb writeObjects:objects]) return fail("Could not set the Mac clipboard.");

    // The general pasteboard can acknowledge a write before it consumes the
    // owner's data. Let AppKit service requests before this short-lived process
    // exits, then give the separate verifier the exact generation it owns.
    NSInteger version = pb.changeCount;
    [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.15]];
    if (pb.changeCount != version) return fail("Clipboard changed during copy.");
    printf("%ld", (long)version);
    return 0;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        @try {
            if (argc != 2) return fail("Expected read, files, png, or text.");
            if (!strcmp(argv[1], "check")) {
                puts("ssh-clipboard/1");
                return 0;
            }
            NSPasteboard *pb;
#ifdef TEST_PASTEBOARD
            NSString *name = NSProcessInfo.processInfo.environment[@"TEST_PASTEBOARD"];
            if (![name hasPrefix:@"ssh-clipboard-test-"]) return fail("Expected a private test board.");
            pb = [NSPasteboard pasteboardWithName:name];
            if (!strcmp(argv[1], "release")) {
                [pb releaseGlobally];
                return 0;
            }
#else
            pb = NSPasteboard.generalPasteboard;
#endif
            if (!pb) return fail("No pasteboard. Log in to the Mac desktop.");
            if (!strcmp(argv[1], "read")) return readClipboard(pb);
            if (!strcmp(argv[1], "verify")) {
                NSData *request = [NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile];
                NSString *version = [[NSString alloc] initWithData:request encoding:NSUTF8StringEncoding];
                if (![version isEqualToString:[@(pb.changeCount) stringValue]]) {
                    return fail("Clipboard changed after copy.");
                }
                return readClipboard(pb);
            }
            return writeClipboard(pb, [NSString stringWithUTF8String:argv[1]]);
        } @catch (NSException *exception) {
            return fail("macOS could not access the clipboard.");
        }
    }
}
