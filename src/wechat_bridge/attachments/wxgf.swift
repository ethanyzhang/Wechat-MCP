// One validated HEVC still in, full-size sRGB PNG out. No media files on disk.
import CoreImage
import Darwin
import Foundation
import VideoToolbox

// Start the native decode timer after Swift has loaded its modules.
alarm(10)
let input = FileHandle.standardInput.readDataToEndOfFile()
var offset = 0
func unit() -> Data {
    guard input.count - offset >= 4 else { exit(1) }
    let count = input[offset..<(offset + 4)].reduce(0) { $0 * 256 + Int($1) }
    offset += 4
    guard count > 0, count <= input.count - offset else { exit(1) }
    defer { offset += count }
    return input.subdata(in: offset..<(offset + count))
}

func decode() throws {
    let format = try CMVideoFormatDescription(hevcParameterSets: [unit(), unit(), unit()])
    let dimensions = format.dimensions
    let width = Int(dimensions.width), height = Int(dimensions.height)
    guard let budget = Int(CommandLine.arguments[1]), width > 0, height > 0 else { exit(1) }
    guard width * height <= budget / 4 else { exit(70) }

    let sample = input[offset...]
    let block = try CMBlockBuffer(length: sample.count)
    try sample.withUnsafeBytes { try block.replaceDataBytes(with: $0) }
    let timing = CMSampleTimingInfo(duration: .invalid, presentationTimeStamp: .zero, decodeTimeStamp: .invalid)
    let buffer = try CMSampleBuffer(dataBuffer: block, formatDescription: format, numSamples: 1,
                                    sampleTimings: [timing], sampleSizes: [sample.count])
    var decoder: VTDecompressionSession?
    guard VTDecompressionSessionCreate(allocator: nil, formatDescription: format, decoderSpecification: nil,
                                       imageBufferAttributes: nil, outputCallback: nil,
                                       decompressionSessionOut: &decoder) == noErr, let decoder else { exit(1) }
    defer { VTDecompressionSessionInvalidate(decoder) }
    var result: CVPixelBuffer?
    let status = VTDecompressionSessionDecodeFrame(decoder, sampleBuffer: buffer, flags: [], infoFlagsOut: nil) {
        status, _, pixels, _, _ in
        guard status == noErr, result == nil, let pixels else { exit(1) }
        result = pixels
    }
    guard status == noErr, let result, CVPixelBufferGetWidth(result) == width,
          CVPixelBufferGetHeight(result) == height, let space = CGColorSpace(name: CGColorSpace.sRGB),
          let png = CIContext().pngRepresentation(of: CIImage(cvPixelBuffer: result), format: .RGBA8,
                                                  colorSpace: space) else { exit(1) }
    guard png.count <= budget else { exit(71) }
    FileHandle.standardOutput.write(png)
}

do { try decode() } catch { exit(1) }
