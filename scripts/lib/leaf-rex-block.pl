#!/usr/bin/perl
use strict;
use warnings;
use Encode qw(decode FB_CROAK);

my ($mode, $live, $dir, $home, $repo) = @ARGV;
die "usage: leaf-rex-block.pl classify|merge <init.lua> <config-dir> <home> ...\n"
  unless defined $home && ($mode eq 'classify' || ($mode eq 'merge' && defined $repo));

my $BEGIN = '-- >>> leaf >>>';
my $END = '-- <<< leaf <<<';
my $MANAGED = '-- Managed by `leaf rex install`; `leaf rex uninstall` removes it.';

sub slurp {
  my ($path) = @_;
  lstat($path) or exit 13;
  exit 13 unless -f _ && !-l _;
  open(my $fh, '<:raw', $path) or exit 13;
  local $/;
  my $content = <$fh>;
  exit 13 unless defined $content;
  close($fh) or exit 13;
  return $content;
}

sub lua_string {
  my ($value) = @_;
  $value =~ s/\\/\\\\/g;
  $value =~ s/"/\\"/g;
  return "\"$value\"";
}

sub loader {
  my ($plugin, $bin) = @_;
  return 'dofile(' . lua_string($plugin) . ').setup({ bin = { ' . lua_string($bin) . ' } })';
}

my $content = slurp($live);
eval { decode('UTF-8', my $copy = $content, FB_CROAK); 1 } or exit 12;
exit 10 if index($content, $BEGIN) < 0 && index($content, $END) < 0;

my $plugin = "$dir/plugins/leaf/init.lua";
my $bin = "$home/.local/bin/leaf";
exit 11 if "$plugin$bin" =~ /[\n\r]/;
my $expected_loader = loader($plugin, $bin);
$content =~ /\A((?:.*\n)?)\Q$BEGIN\E\n\Q$MANAGED\E\n-- plugin: ([0-9a-f]{16})\n\Q$expected_loader\E\n-- open: ([^\n\r]*)\n\Q$END\E\n\z/s
  or exit 11;
my ($hash, $open) = ($2, $3);
my $begins = () = $content =~ /\Q$BEGIN\E/g;
my $ends = () = $content =~ /\Q$END\E/g;
exit 11 unless $begins == 1 && $ends == 1;

my $block = join("\n", $BEGIN, $MANAGED, "-- plugin: $hash", $expected_loader, "-- open: $open", $END) . "\n";
binmode STDOUT;
if ($mode eq 'classify') {
  print $block;
  exit 0;
}
my $base = slurp($repo);
$base =~ s/\n+\z//;
print(($base =~ /\S/ ? "$base\n\n" : '') . $block);
exit 0;
