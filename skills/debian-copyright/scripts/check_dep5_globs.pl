#!/usr/bin/env perl
# Check DEP-5 Files patterns against the tracked source tree using Lintian's
# Deb822 parser and glob implementation. Run from the source-package root:
#   perl -I/usr/share/lintian/lib <skill-dir>/scripts/check_dep5_globs.pl [debian/copyright]
# Exit 0 means no unmatched or fully shadowed patterns; exit 1 means findings.
use v5.20;
use warnings;
use utf8;
use Lintian::Deb822;
use Lintian::Util qw(match_glob);

my $copyright = shift // 'debian/copyright';
open(my $git, '-|', 'git', 'ls-files')
  or die "Cannot run git ls-files: $!\n";
my @names = <$git>;
chomp @names;
close($git);
die "git ls-files failed\n" if $?;

my $deb822 = Lintian::Deb822->new;
my @sections = $deb822->read_file($copyright);
my (%matches, %winners, %positions, %repeated_in_section);

for my $section (@sections) {
    next unless $section->declares('Files');
    my %same_section;
    for my $wildcard ($section->trimmed_list('Files')) {
        $positions{$wildcard} //= $section->position('Files');
        my @covered = match_glob($wildcard, @names);
        $matches{$wildcard} += scalar @covered;
        $repeated_in_section{$wildcard} = 1 if $same_section{$wildcard}++;
        $winners{$_} = $wildcard for @covered;
    }
}

my %final_winner;
$final_winner{$_} = 1 for values %winners;
my ($no_match, $shadowed) = (0, 0);
for my $wildcard (sort keys %positions) {
    if (!$matches{$wildcard}) {
        print "NO_MATCH line $positions{$wildcard}: $wildcard\n";
        $no_match++;
    } elsif (!$final_winner{$wildcard} && !$repeated_in_section{$wildcard}) {
        print "FULLY_SHADOWED line $positions{$wildcard}: $wildcard"
          . " ($matches{$wildcard} initial matches)\n";
        $shadowed++;
    }
}
print "SUMMARY: " . scalar(@names) . ' files, ' . scalar(keys %positions)
  . " unique patterns, $no_match unmatched, $shadowed fully shadowed\n";
exit($no_match || $shadowed ? 1 : 0);
